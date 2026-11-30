"""Small, explicit clients for the official Douyin OAuth/live-play APIs."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from typing import Any, Mapping

import httpx


DOUYIN_OAUTH_AUTHORIZE_URL = "https://open.douyin.com/platform/oauth/connect/"
DOUYIN_ACCESS_TOKEN_URL = "https://open.douyin.com/oauth/access_token/"
DOUYIN_REFRESH_TOKEN_URL = "https://open.douyin.com/oauth/refresh_token/"
DOUYIN_LIVE_TASK_START_URL = "https://webcast.bytedance.com/api/live_data/task/start"
DOUYIN_LIVE_TASK_GET_URL = "https://webcast.bytedance.com/api/live_data/task/get"
DOUYIN_LIVE_TASK_STOP_URL = "https://webcast.bytedance.com/api/live_data/task/stop"
DOUYIN_MESSAGE_TYPES = {"live_comment", "live_gift", "live_like", "live_fansclub"}


class DouyinConfigurationError(RuntimeError):
    pass


class DouyinApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def _require_response(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise DouyinApiError("抖音接口返回了无法解析的响应", status_code=response.status_code) from exc
    if not isinstance(payload, dict):
        raise DouyinApiError("抖音接口返回格式无效", status_code=response.status_code, payload=payload)
    # Douyin APIs have used both `data.error_code` and top-level error fields.
    data = payload.get("data")
    error_code = payload.get("error_code")
    if isinstance(data, dict):
        error_code = data.get("error_code", error_code)
    if response.is_error or (error_code not in (None, 0, "0", "")):
        message = payload.get("description") or payload.get("message")
        if isinstance(data, dict):
            message = data.get("description") or data.get("message") or message
        raise DouyinApiError(str(message or "抖音接口调用失败"), status_code=response.status_code, payload=payload)
    return payload


def _payload_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def authorization_url(*, client_key: str, redirect_uri: str, scope: str, state: str) -> str:
    if not client_key or not redirect_uri:
        raise DouyinConfigurationError("DOUYIN_CLIENT_KEY 和 DOUYIN_REDIRECT_URI 未配置")
    from urllib.parse import urlencode

    return DOUYIN_OAUTH_AUTHORIZE_URL + "?" + urlencode({
        "client_key": client_key,
        "response_type": "code",
        "scope": scope,
        "redirect_uri": redirect_uri,
        "state": state,
    })


async def exchange_code(*, client_key: str, client_secret: str, code: str, redirect_uri: str, timeout: float) -> dict[str, Any]:
    if not client_key or not client_secret or not redirect_uri:
        raise DouyinConfigurationError("抖音 OAuth 配置不完整")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        try:
            response = await client.post(DOUYIN_ACCESS_TOKEN_URL, json={
                "client_key": client_key,
                "client_secret": client_secret,
                "code": code,
                "grant_type": "authorization_code",
            })
        except httpx.HTTPError as exc:
            raise DouyinApiError("无法连接抖音授权接口") from exc
    return _payload_data(_require_response(response))


async def refresh_access_token(*, client_key: str, client_secret: str, refresh_token: str, timeout: float) -> dict[str, Any]:
    if not client_key or not client_secret:
        raise DouyinConfigurationError("抖音 OAuth 配置不完整")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        try:
            response = await client.post(DOUYIN_REFRESH_TOKEN_URL, json={
                "client_key": client_key,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            })
        except httpx.HTTPError as exc:
            raise DouyinApiError("无法连接抖音刷新令牌接口") from exc
    return _payload_data(_require_response(response))


def token_expiry(seconds: Any, *, fallback_days: int | None = None) -> datetime | None:
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        value = 0
    if value > 0:
        return datetime.now(timezone.utc) + timedelta(seconds=value)
    if fallback_days is not None:
        return datetime.now(timezone.utc) + timedelta(days=fallback_days)
    return None


async def live_task_request(*, action: str, roomid: str, appid: str, access_token: str, msg_type: str, timeout: float) -> dict[str, Any]:
    if msg_type not in DOUYIN_MESSAGE_TYPES:
        raise ValueError("unsupported Douyin message type")
    endpoint = {
        "start": DOUYIN_LIVE_TASK_START_URL,
        "get": DOUYIN_LIVE_TASK_GET_URL,
        "stop": DOUYIN_LIVE_TASK_STOP_URL,
    }[action]
    headers = {"access-token": access_token, "content-type": "application/json"}
    body = {"roomid": roomid, "appid": appid, "msg_type": msg_type}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        try:
            response = await (client.get(endpoint, headers=headers, params=body) if action == "get" else client.post(endpoint, headers=headers, json=body))
        except httpx.HTTPError as exc:
            raise DouyinApiError("无法连接抖音直播数据接口") from exc
    return _require_response(response)


def verify_live_callback_signature(*, headers: Mapping[str, str], body: bytes, secret: str) -> None:
    """Verify the MD5+Base64 signature specified by Douyin live-play docs."""
    supplied = headers.get("x-signature") or headers.get("X-Signature")
    if not supplied:
        raise ValueError("missing x-signature")
    signed_header_names = {"x-nonce-str", "x-timestamp", "x-roomid", "x-msg-type"}
    signed_headers = {
        str(key).lower(): str(value)
        for key, value in headers.items()
        if str(key).lower() in signed_header_names
    }
    if signed_header_names - set(signed_headers):
        raise ValueError("missing Douyin callback signature headers")
    canonical = "&".join(f"{key}={signed_headers[key]}" for key in sorted(signed_headers))
    digest = hashlib.md5((canonical + body.decode("utf-8") + secret).encode("utf-8")).digest()
    expected = base64.b64encode(digest).decode("ascii")
    if not hmac.compare_digest(supplied, expected):
        raise ValueError("invalid x-signature")


def callback_items(body: bytes) -> list[dict[str, Any]]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid JSON callback payload") from exc
    if isinstance(payload, list):
        values = payload
    elif isinstance(payload, dict):
        values = payload.get("data", payload.get("items", [payload]))
    else:
        values = []
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise ValueError("callback payload must contain an array of objects")
    return values
