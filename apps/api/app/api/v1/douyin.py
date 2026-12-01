"""Douyin OAuth and live-play data integration.

The account OAuth flow and live-play credentials are deliberately separate:
OAuth grants account open APIs, while live comments/gifts/likes are available
only to an approved Douyin live-play application mounted in the live room.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.config import settings
from ...db.session import get_db
from ...models.account import User
from ...models.douyin import DouyinConnection, DouyinLiveBinding, DouyinOAuthState
from ...models.live_run import LiveRun
from ...models.live_room import utc_now
from ...repositories.live_rooms import get_live_room
from ...repositories import platform_events
from ...schemas.douyin import (
    DouyinConnectionResponse,
    DouyinLiveBindingCreate,
    DouyinLiveBindingResponse,
    DouyinLiveTaskRequest,
    DouyinLiveTaskResponse,
    DouyinOAuthStartResponse,
)
from ...schemas.platform_event import PlatformEventCreate
from ...security import SecretConfigurationError, SecretDecryptionError, decrypt_secret, encrypt_secret
from ...security.accounts import owns, require_user
from ...services.douyin import (
    DOUYIN_MESSAGE_TYPES,
    DouyinApiError,
    DouyinConfigurationError,
    authorization_url,
    callback_items,
    exchange_code,
    live_task_request,
    refresh_access_token,
    token_expiry,
    verify_live_callback_signature,
)
from ...services.platforms import FixedWindowRateLimiter


router = APIRouter(prefix="/douyin", tags=["douyin"])
callback_rate_limiter = FixedWindowRateLimiter()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _oauth_callback_error(request: Request, reason: str, detail: str, status_code: int) -> RedirectResponse:
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(url=f"/platforms?douyin=error&reason={reason}", status_code=status.HTTP_303_SEE_OTHER)
    raise HTTPException(status_code=status_code, detail=detail)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _scopes(value: str) -> list[str]:
    return [item for item in value.replace(",", " ").split() if item]


def _scope_text(value: Any, fallback: str = "") -> str:
    if isinstance(value, (list, tuple, set)):
        return " ".join(str(item) for item in value if str(item).strip())
    return str(value or fallback)


def _connection_response(connection: DouyinConnection) -> DouyinConnectionResponse:
    return DouyinConnectionResponse(
        id=connection.id,
        open_id=connection.open_id,
        scopes=_scopes(connection.scopes),
        status=connection.status,
        access_token_expires_at=connection.access_token_expires_at,
        refresh_token_expires_at=connection.refresh_token_expires_at,
        last_error=connection.last_error,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
    )


def _callback_url(binding_id: str, request: Request | None = None) -> str:
    configured_base = settings.douyin_live_callback_base_url.strip().rstrip("/")
    if configured_base:
        return configured_base + f"/api/v1/douyin/live-bindings/{binding_id}/webhook"
    if request is not None:
        forwarded_host = request.headers.get("x-forwarded-host")
        forwarded_proto = request.headers.get("x-forwarded-proto", "https")
        if forwarded_host:
            return f"{forwarded_proto}://{forwarded_host}" + f"/api/v1/douyin/live-bindings/{binding_id}/webhook"
        return str(request.base_url).rstrip("/") + f"/api/v1/douyin/live-bindings/{binding_id}/webhook"
    return f"/api/v1/douyin/live-bindings/{binding_id}/webhook"


def _binding_response(binding: DouyinLiveBinding, request: Request | None = None) -> DouyinLiveBindingResponse:
    return DouyinLiveBindingResponse(
        id=binding.id,
        live_room_id=binding.live_room_id,
        roomid=binding.roomid,
        appid=binding.appid,
        live_run_id=binding.live_run_id,
        status=binding.status,
        task_status={str(k): str(v) for k, v in (binding.task_status or {}).items()},
        last_error=binding.last_error,
        callback_url=_callback_url(binding.id, request),
        created_at=binding.created_at,
        updated_at=binding.updated_at,
    )


def _owned_connection(db: Session, connection_id: str, user: User) -> DouyinConnection:
    row = db.get(DouyinConnection, connection_id)
    if row is None or not owns(row.owner_id, user):
        raise HTTPException(status_code=404, detail="Douyin connection not found")
    return row


def _owned_binding(db: Session, binding_id: str, user: User) -> DouyinLiveBinding:
    row = db.get(DouyinLiveBinding, binding_id)
    if row is None or not owns(row.owner_id, user):
        raise HTTPException(status_code=404, detail="Douyin live binding not found")
    return row


@router.get("/oauth/start", response_model=DouyinOAuthStartResponse)
def start_oauth(db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinOAuthStartResponse:
    redirect_uri = settings.douyin_redirect_uri.strip()
    if not settings.douyin_client_key.strip() or not redirect_uri:
        raise HTTPException(status_code=503, detail="抖音 OAuth 尚未配置 client key 或回调地址")
    state = secrets.token_urlsafe(32)
    expires_at = _now().replace(microsecond=0)
    from datetime import timedelta
    expires_at += timedelta(seconds=settings.douyin_oauth_state_ttl_seconds)
    db.add(DouyinOAuthState(state=state, owner_id=user.id, redirect_uri=redirect_uri, expires_at=expires_at))
    db.commit()
    try:
        url = authorization_url(
            client_key=settings.douyin_client_key,
            redirect_uri=redirect_uri,
            scope=" ".join(_scopes(settings.douyin_scopes)),
            state=state,
        )
    except DouyinConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return DouyinOAuthStartResponse(authorization_url=url, state=state, expires_at=expires_at)


@router.get("/oauth/callback", response_model=DouyinConnectionResponse)
async def oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> DouyinConnectionResponse | RedirectResponse:
    if error:
        return _oauth_callback_error(request, "denied", f"抖音授权被拒绝: {error[:200]}", 400)
    if not code or not state:
        return _oauth_callback_error(request, "missing_code", "缺少抖音授权 code 或 state", 400)
    oauth_state = db.get(DouyinOAuthState, state)
    if oauth_state is None or oauth_state.used_at is not None or _aware(oauth_state.expires_at) <= _now():
        return _oauth_callback_error(request, "expired", "抖音授权 state 无效或已过期", 400)
    # Consume the one-time state before the network call to prevent replay.
    oauth_state.used_at = _now()
    db.commit()
    try:
        token = await exchange_code(
            client_key=settings.douyin_client_key,
            client_secret=settings.douyin_client_secret,
            code=code,
            redirect_uri=oauth_state.redirect_uri,
            timeout=settings.douyin_api_timeout_seconds,
        )
    except (DouyinApiError, DouyinConfigurationError) as exc:
        return _oauth_callback_error(request, "exchange_failed", str(exc), 502)
    access_token = str(token.get("access_token") or "")
    open_id = str(token.get("open_id") or "")
    if not access_token or not open_id:
        return _oauth_callback_error(request, "invalid_token", "抖音授权响应缺少 access_token 或 open_id", 502)
    refresh_token = str(token.get("refresh_token") or "")
    connection = db.scalar(select(DouyinConnection).where(
        DouyinConnection.owner_id == oauth_state.owner_id,
        DouyinConnection.open_id == open_id,
    ))
    if connection is None:
        connection = DouyinConnection(
            owner_id=oauth_state.owner_id,
            open_id=open_id,
            access_token_ciphertext="",
            refresh_token_ciphertext="",
            scopes="",
        )
        db.add(connection)
        db.flush()
    try:
        connection.access_token_ciphertext = encrypt_secret(access_token, connection.id)
        connection.refresh_token_ciphertext = encrypt_secret(refresh_token, connection.id)
    except SecretConfigurationError as exc:
        db.rollback()
        return _oauth_callback_error(request, "encryption_key", "服务端未配置凭据加密密钥", 503)
    connection.access_token_expires_at = token_expiry(token.get("expires_in"))
    connection.refresh_token_expires_at = token_expiry(token.get("refresh_expires_in"))
    connection.scopes = _scope_text(token.get("scope"), settings.douyin_scopes)
    connection.status = "active"
    connection.last_error = None
    db.commit()
    db.refresh(connection)
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(url="/platforms?douyin=connected", status_code=status.HTTP_303_SEE_OTHER)
    return _connection_response(connection)


@router.get("/oauth/connections", response_model=list[DouyinConnectionResponse])
def list_oauth_connections(db: Session = Depends(get_db), user: User = Depends(require_user)) -> list[DouyinConnectionResponse]:
    rows = db.scalars(select(DouyinConnection).where(DouyinConnection.owner_id == user.id).order_by(DouyinConnection.created_at.desc())).all()
    return [_connection_response(row) for row in rows]


@router.post("/oauth/connections/{connection_id}/refresh", response_model=DouyinConnectionResponse)
async def refresh_oauth_connection(connection_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinConnectionResponse:
    connection = _owned_connection(db, connection_id, user)
    try:
        refresh_token = decrypt_secret(connection.refresh_token_ciphertext, connection.id)
    except (SecretConfigurationError, SecretDecryptionError) as exc:
        raise HTTPException(status_code=503, detail="抖音刷新令牌无法解密") from exc
    try:
        token = await refresh_access_token(
            client_key=settings.douyin_client_key,
            client_secret=settings.douyin_client_secret,
            refresh_token=refresh_token,
            timeout=settings.douyin_api_timeout_seconds,
        )
    except (DouyinApiError, DouyinConfigurationError) as exc:
        connection.status = "error"
        connection.last_error = str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    access_token = str(token.get("access_token") or "")
    if not access_token:
        raise HTTPException(status_code=502, detail="抖音刷新响应缺少 access_token")
    connection.access_token_ciphertext = encrypt_secret(access_token, connection.id)
    if token.get("refresh_token"):
        connection.refresh_token_ciphertext = encrypt_secret(str(token["refresh_token"]), connection.id)
    connection.access_token_expires_at = token_expiry(token.get("expires_in"))
    connection.refresh_token_expires_at = token_expiry(token.get("refresh_expires_in")) or connection.refresh_token_expires_at
    connection.status = "active"
    connection.last_error = None
    db.commit()
    db.refresh(connection)
    return _connection_response(connection)


@router.delete("/oauth/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def disconnect_oauth(connection_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> Response:
    connection = _owned_connection(db, connection_id, user)
    connection.status = "revoked"
    connection.last_error = None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/live-bindings", response_model=DouyinLiveBindingResponse, status_code=status.HTTP_201_CREATED)
def create_live_binding(payload: DouyinLiveBindingCreate, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinLiveBindingResponse:
    room = get_live_room(db, payload.live_room_id)
    if room is None or not owns(room.owner_id, user):
        raise HTTPException(status_code=404, detail="live room not found")
    if payload.live_run_id:
        live_run = db.get(LiveRun, payload.live_run_id)
        if live_run is None or live_run.live_room_id != payload.live_room_id:
            raise HTTPException(status_code=422, detail="live run does not belong to the live room")
    binding = db.scalar(select(DouyinLiveBinding).where(
        DouyinLiveBinding.owner_id == user.id,
        DouyinLiveBinding.live_room_id == payload.live_room_id,
    ))
    if binding is None:
        binding = DouyinLiveBinding(
            owner_id=user.id,
            live_room_id=payload.live_room_id,
            roomid=payload.roomid,
            appid=payload.appid,
            access_token_ciphertext="",
            callback_secret_ciphertext="",
            task_status={},
        )
        db.add(binding)
        db.flush()
    try:
        binding.access_token_ciphertext = encrypt_secret(payload.access_token, binding.id)
        binding.callback_secret_ciphertext = encrypt_secret(payload.callback_secret, binding.id)
    except SecretConfigurationError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="服务端未配置凭据加密密钥") from exc
    binding.roomid = payload.roomid
    binding.appid = payload.appid
    binding.live_run_id = payload.live_run_id
    binding.status = "enabled"
    binding.task_status = {message_type: "stopped" for message_type in DOUYIN_MESSAGE_TYPES}
    binding.last_error = None
    db.commit()
    db.refresh(binding)
    return _binding_response(binding, request)


@router.get("/live-bindings", response_model=list[DouyinLiveBindingResponse])
def list_live_bindings(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> list[DouyinLiveBindingResponse]:
    rows = db.scalars(select(DouyinLiveBinding).where(DouyinLiveBinding.owner_id == user.id).order_by(DouyinLiveBinding.created_at.desc())).all()
    return [_binding_response(row, request) for row in rows]


@router.get("/live-bindings/{binding_id}", response_model=DouyinLiveBindingResponse)
def get_live_binding(binding_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinLiveBindingResponse:
    return _binding_response(_owned_binding(db, binding_id, user), request)


async def _run_task_action(binding: DouyinLiveBinding, action: str, message_types: list[str], db: Session) -> dict[str, dict]:
    try:
        access_token = decrypt_secret(binding.access_token_ciphertext, binding.id)
    except (SecretConfigurationError, SecretDecryptionError) as exc:
        raise HTTPException(status_code=503, detail="抖音直播玩法 access token 无法解密") from exc
    statuses = dict(binding.task_status or {})
    results: dict[str, dict] = {}
    for message_type in message_types:
        try:
            response = await live_task_request(
                action=action,
                roomid=binding.roomid,
                appid=binding.appid,
                access_token=access_token,
                msg_type=message_type,
                timeout=settings.douyin_api_timeout_seconds,
            )
            if action == "start":
                statuses[message_type] = "started"
            elif action == "stop":
                statuses[message_type] = "stopped"
            results[message_type] = {"ok": True, "response": response}
        except (DouyinApiError, ValueError) as exc:
            statuses[message_type] = "error"
            results[message_type] = {"ok": False, "error": str(exc)}
    binding.task_status = statuses
    if any(not item.get("ok") for item in results.values()):
        binding.last_error = "; ".join(f"{key}: {value.get('error', 'failed')}" for key, value in results.items() if not value.get("ok"))[:500]
    else:
        binding.last_error = None
    db.commit()
    db.refresh(binding)
    return results


@router.post("/live-bindings/{binding_id}/tasks/start", response_model=DouyinLiveTaskResponse)
async def start_live_tasks(binding_id: str, payload: DouyinLiveTaskRequest, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinLiveTaskResponse:
    binding = _owned_binding(db, binding_id, user)
    results = await _run_task_action(binding, "start", list(dict.fromkeys(payload.message_types)), db)
    return DouyinLiveTaskResponse(binding=_binding_response(binding, request), results=results)


@router.post("/live-bindings/{binding_id}/tasks/stop", response_model=DouyinLiveTaskResponse)
async def stop_live_tasks(binding_id: str, payload: DouyinLiveTaskRequest, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinLiveTaskResponse:
    binding = _owned_binding(db, binding_id, user)
    results = await _run_task_action(binding, "stop", list(dict.fromkeys(payload.message_types)), db)
    return DouyinLiveTaskResponse(binding=_binding_response(binding, request), results=results)


@router.get("/live-bindings/{binding_id}/tasks", response_model=DouyinLiveTaskResponse)
async def get_live_tasks(binding_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)) -> DouyinLiveTaskResponse:
    binding = _owned_binding(db, binding_id, user)
    results = await _run_task_action(binding, "get", sorted(DOUYIN_MESSAGE_TYPES), db)
    return DouyinLiveTaskResponse(binding=_binding_response(binding, request), results=results)


def _event_time(value: Any) -> datetime:
    try:
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        return datetime.fromtimestamp(timestamp, timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return utc_now()


@router.post("/live-bindings/{binding_id}/webhook")
async def receive_live_webhook(
    binding_id: str,
    request: Request,
    x_roomid: str | None = Header(default=None),
    x_msg_type: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, int | bool]:
    binding = db.get(DouyinLiveBinding, binding_id)
    if binding is None or binding.status != "enabled":
        raise HTTPException(status_code=404, detail="Douyin live binding not found")
    client_host = request.client.host if request.client else "unknown"
    if not callback_rate_limiter.allow(f"douyin:{binding_id}:{client_host}", settings.douyin_live_callback_rate_limit_per_minute):
        raise HTTPException(status_code=429, detail="Douyin callback rate limit exceeded", headers={"Retry-After": "60"})
    body = await request.body()
    if len(body) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Douyin callback payload too large")
    if x_roomid and x_roomid != binding.roomid:
        raise HTTPException(status_code=400, detail="Douyin callback roomid does not match binding")
    message_type = (x_msg_type or "").lower()
    if message_type not in DOUYIN_MESSAGE_TYPES:
        raise HTTPException(status_code=400, detail="unsupported Douyin callback message type")
    try:
        secret = decrypt_secret(binding.callback_secret_ciphertext, binding.id)
        verify_live_callback_signature(headers=dict(request.headers), body=body, secret=secret)
        items = callback_items(body)
    except (SecretConfigurationError, SecretDecryptionError) as exc:
        raise HTTPException(status_code=503, detail="抖音回调密钥无法解密") from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    type_mapping = {"live_comment": "comment", "live_gift": "gift", "live_like": "like", "live_fansclub": "follow"}
    accepted = 0
    duplicates = 0
    skipped = 0
    for item in items:
        if item.get("test") is True:
            skipped += 1
            continue
        msg_id = str(item.get("msg_id") or "")
        if not msg_id:
            msg_id = hashlib.sha256(body + repr(sorted(item.items())).encode("utf-8")).hexdigest()
        elif len(msg_id) > 160:
            msg_id = hashlib.sha256(msg_id.encode("utf-8")).hexdigest()
        event_type = type_mapping[message_type]
        quantity_value = item.get("gift_num", item.get("count", item.get("like_num", 1)))
        try:
            quantity = max(1, int(quantity_value))
        except (TypeError, ValueError):
            quantity = 1
        content = item.get("content") if event_type == "comment" else None
        if event_type == "comment" and not str(content or "").strip():
            skipped += 1
            continue
        event = PlatformEventCreate(
            external_event_id=f"{message_type}:{msg_id}",
            event_type=event_type,
            live_room_id=binding.live_room_id,
            live_run_id=binding.live_run_id,
            actor_id=(str(item.get("sec_openid") or "")[:200] or None),
            actor_name=(str(item.get("nickname") or "")[:200] or None),
            actor_avatar_url=(str(item.get("avatar_url") or "")[:1000] or None),
            content=str(content)[:4000] if content is not None else None,
            quantity=quantity,
            data={**item, "douyinMessageType": message_type},
            occurred_at=_event_time(item.get("timestamp")),
        )
        _, duplicate = platform_events.create_event(db, platform="douyin", payload=event)
        if duplicate:
            duplicates += 1
        else:
            accepted += 1
    return {"accepted": accepted, "duplicates": duplicates, "skipped": skipped}
