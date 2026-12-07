"""Background bridge from DyHub's SSE stream into normalized live events.

DyHub is deliberately kept as a separate process. It owns the browser/Cookie
session required by Douyin, while AvatarLive owns room mapping and analytics.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from loguru import logger
from sqlalchemy import select

from ..core.config import settings
from ..db.session import SessionLocal
from ..models.live_room_data_source import LiveRoomDataSource
from ..repositories import platform_events
from ..schemas.platform_event import PlatformEventCreate
from ..models.live_room import utc_now
from .live_event_identity import actor_id


ROOM_ID_PATTERN = re.compile(r"(?<!\d)(\d{6,30})(?!\d)")
EVENT_TYPES = "chat,gift,member,like,follow,room,roomStatus"
ROOM_STATUS_POLL_SECONDS = 2


def _closed_state(message: str) -> str:
    if "未开播" in message:
        return "waiting"
    if "已结束" in message:
        return "ended"
    return "reconnecting"


def extract_douyin_room_id(source_url: str) -> str:
    """Extract a web room id from a pasted Douyin live URL."""
    parsed = urlparse(source_url.strip())
    query = parse_qs(parsed.query)
    for key in ("room_id", "roomId", "rid", "web_rid", "webRid"):
        values = query.get(key) or []
        match = ROOM_ID_PATTERN.search(values[0]) if values else None
        if match:
            return match.group(1)
    match = ROOM_ID_PATTERN.search(parsed.path)
    if match:
        return match.group(1)
    match = ROOM_ID_PATTERN.search(source_url)
    if match:
        return match.group(1)
    raise ValueError("无法从链接识别抖音直播间号，请粘贴 live.douyin.com/数字 的直播链接")


def _event_datetime(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        return datetime.fromtimestamp(timestamp, timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return utc_now()


def _map_event(source: LiveRoomDataSource, raw: dict[str, Any]) -> PlatformEventCreate | None:
    raw_type = str(raw.get("type") or "").strip()
    mapped = {
        "chat": "comment",
        "gift": "gift",
        "member": "viewer_enter",
        "like": "like",
        "follow": "follow",
        "room": "system",
        "roomStatus": "system",
    }.get(raw_type)
    if not mapped:
        return None
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    content = data.get("content") or raw.get("content")
    if raw_type == "chat" and not str(content or "").strip():
        return None
    quantity = data.get("count") or data.get("repeatCount") or data.get("groupCount") or 1
    try:
        quantity = max(1, int(quantity))
    except (TypeError, ValueError):
        quantity = 1
    quantity = min(quantity, 1_000_000)
    external_id = str(raw.get("id") or raw.get("msgId") or "")
    if not external_id:
        # Room status events do not always carry an id. Include the timestamp
        # so reconnecting does not collapse distinct status transitions.
        external_id = f"dyhub:{raw_type}:{raw.get('ts') or raw.get('receivedAt') or utc_now().timestamp()}"
    merged_data = dict(data)
    if isinstance(user, dict):
        for key in ("payLevel", "fansClub", "badges"):
            if key in user:
                merged_data[key] = user[key]
    merged_data["dyhubType"] = raw_type
    if raw_type == "roomStatus":
        merged_data["status"] = data.get("status")
        if data.get("message"):
            merged_data["message"] = data["message"]
    return PlatformEventCreate(
        external_event_id=external_id,
        event_type=mapped,
        live_room_id=source.live_room_id,
        actor_id=actor_id("douyin", str(user.get("id") or ""), str(user.get("secUid") or "")),
        actor_name=str(user.get("nickname") or "") or None,
        actor_avatar_url=str(user.get("avatar") or "") or None,
        content=str(content) if content is not None else None,
        quantity=quantity,
        data=merged_data,
        occurred_at=_event_datetime(raw.get("ts") or raw.get("receivedAt")),
    )


class DouyinCollectorManager:
    """Own one reconnecting SSE task for every enabled data source."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closing = False

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._closing = False
        with SessionLocal() as db:
            source_ids = list(db.scalars(select(LiveRoomDataSource.id).where(LiveRoomDataSource.enabled.is_(True))))
        for source_id in source_ids:
            self.request_start(source_id)

    async def shutdown(self) -> None:
        self._closing = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    def request_start(self, source_id: str) -> None:
        if self._closing or self._loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._schedule(source_id)
        else:
            self._loop.call_soon_threadsafe(self._schedule, source_id)

    def request_stop(self, source_id: str) -> None:
        if self._loop is None:
            return
        def cancel() -> None:
            task = self._tasks.pop(source_id, None)
            if task:
                task.cancel()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            cancel()
        else:
            self._loop.call_soon_threadsafe(cancel)

    def request_restart(self, source_id: str) -> None:
        if self._loop is None:
            return
        def restart() -> None:
            task = self._tasks.get(source_id)
            if task and not task.done():
                task.cancel()
                task.add_done_callback(lambda _: self._schedule(source_id))
            else:
                self._schedule(source_id)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            restart()
        else:
            self._loop.call_soon_threadsafe(restart)

    def request_disconnect_room(self, room_id: str) -> None:
        if self._loop is None or not room_id:
            return
        self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._disconnect(room_id)))

    def _schedule(self, source_id: str) -> None:
        existing = self._tasks.get(source_id)
        if existing and not existing.done():
            return
        self._tasks[source_id] = asyncio.create_task(self._run(source_id), name=f"douyin-source-{source_id}")

    def _update_source(self, source_id: str, **values: Any) -> bool:
        with SessionLocal() as db:
            source = db.get(LiveRoomDataSource, source_id)
            if source is None:
                return False
            for key, value in values.items():
                setattr(source, key, value)
            source.updated_at = utc_now()
            db.commit()
            return bool(source.enabled)

    async def _connect(self, client: httpx.AsyncClient, source: LiveRoomDataSource) -> None:
        if not settings.dyhub_base_url:
            raise RuntimeError("未配置 DYHUB_BASE_URL，无法启动抖音采集")
        response = await client.post(
            f"{settings.dyhub_base_url.rstrip('/')}/api/rooms/connect",
            json={"roomId": source.external_room_id},
        )
        if response.status_code >= 400:
            detail = response.text[:500]
            raise RuntimeError(f"DyHub 连接失败（{response.status_code}）：{detail}")

    async def _consume(self, client: httpx.AsyncClient, source: LiveRoomDataSource) -> str | None:
        url = f"{settings.dyhub_base_url.rstrip('/')}/api/events"
        params = {"roomId": source.external_room_id, "types": EVENT_TYPES}
        async with client.stream("GET", url, params=params, timeout=None, headers={"Accept": "text/event-stream"}) as response:
            if response.status_code >= 400:
                raise RuntimeError(f"DyHub SSE 连接失败（{response.status_code}）：{(await response.aread())[:500].decode(errors='replace')}")
            pending: list[str] = []
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    pending.append(line[5:].strip())
                    continue
                if line.strip() or not pending:
                    continue
                payload = "".join(pending)
                pending.clear()
                try:
                    raw = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(raw, dict):
                    if raw.get("type") == "__connected":
                        room = raw.get("room") or {}
                        if isinstance(room, dict) and room.get("status") == "live":
                            self._update_source(source.id, status="collecting", last_error=None)
                        elif isinstance(room, dict) and room.get("status") in {"closed", "error"}:
                            message = str(room.get("error") or "DyHub 房间连接已关闭")[:1000]
                            state = _closed_state(message) if room["status"] == "closed" else "error"
                            self._update_source(source.id, status=state, last_error=message)
                            return state
                        continue
                    self._store_event(source.id, raw)
                    if raw.get("type") == "roomStatus":
                        data = raw.get("data") or {}
                        if isinstance(data, dict) and data.get("status") in {"closed", "error", "stopped"}:
                            if data["status"] == "closed":
                                return _closed_state(str(data.get("message") or ""))
                            return "error" if data["status"] == "error" else "reconnecting"
        return None

    async def _poll_room_status(self, client: httpx.AsyncClient, source: LiveRoomDataSource) -> str:
        """Detect connection failures that older DyHub versions omit from SSE."""
        url = f"{settings.dyhub_base_url.rstrip('/')}/api/rooms/{source.external_room_id}"
        was_live = False
        while True:
            try:
                response = await client.get(url, timeout=10.0)
                if response.status_code == 404:
                    return "reconnecting"
                response.raise_for_status()
                room = response.json().get("room")
                if isinstance(room, dict):
                    status = room.get("status")
                    progress = room.get("progress")
                    progress = progress if isinstance(progress, dict) else {}
                    if status == "live":
                        if not was_live:
                            self._update_source(source.id, status="collecting", last_error=None)
                        was_live = True
                    elif status in {"closed", "error", "stopped"} or progress.get("step") == "error":
                        message = str(room.get("error") or progress.get("detail") or "DyHub 房间连接异常")[:1000]
                        if status == "closed":
                            state = _closed_state(message)
                        elif status == "stopped":
                            state = "reconnecting"
                        else:
                            state = "error"
                        self._update_source(source.id, status=state, last_error=message)
                        return state
                    else:
                        was_live = False
            except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                logger.debug("DyHub room status {} unavailable: {}", source.external_room_id, exc)
            await asyncio.sleep(ROOM_STATUS_POLL_SECONDS)

    async def _consume_with_status(self, client: httpx.AsyncClient, source: LiveRoomDataSource) -> str | None:
        stream_task = asyncio.create_task(self._consume(client, source))
        status_task = asyncio.create_task(self._poll_room_status(client, source))
        try:
            done, _ = await asyncio.wait({stream_task, status_task}, return_when=asyncio.FIRST_COMPLETED)
            return stream_task.result() if stream_task in done else status_task.result()
        finally:
            for task in (stream_task, status_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stream_task, status_task, return_exceptions=True)

    async def _disconnect(self, room_id: str) -> None:
        if not settings.dyhub_base_url:
            return
        if not room_id:
            return
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                await client.post(
                    f"{settings.dyhub_base_url.rstrip('/')}/api/rooms/{room_id}/disconnect"
                )
        except Exception as exc:
            logger.debug("DyHub disconnect {} failed: {}", room_id, exc)

    def _store_event(self, source_id: str, raw: dict[str, Any]) -> None:
        with SessionLocal() as db:
            source = db.get(LiveRoomDataSource, source_id)
            if source is None or not source.enabled:
                return
            payload = _map_event(source, raw)
            if payload is None:
                return
            if raw.get("type") == "roomStatus":
                data = raw.get("data") or {}
                status = data.get("status") if isinstance(data, dict) else None
                if status in {"connecting", "live", "closed", "error", "stopped"}:
                    source.status = {
                        "connecting": "connecting",
                        "live": "collecting",
                        "closed": _closed_state(str(data.get("message") or "")),
                        "error": "error",
                        "stopped": "reconnecting",
                    }[status]
                    source.last_error = str(data.get("message") or "DyHub 房间连接异常")[:1000] if status in {"closed", "error", "stopped"} else None
            _, duplicate = platform_events.create_event(db, platform="douyin", payload=payload)
            if not duplicate:
                source.received_events += 1
            source.last_event_at = utc_now()
            db.commit()

    async def _run(self, source_id: str) -> None:
        external_room_id = ""
        try:
            while not self._closing:
                with SessionLocal() as db:
                    source = db.get(LiveRoomDataSource, source_id)
                    if source is None or not source.enabled:
                        return
                    source_snapshot = {
                        "id": source.id,
                        "live_room_id": source.live_room_id,
                        "platform": source.platform,
                        "source_url": source.source_url,
                        "external_room_id": source.external_room_id,
                        "enabled": source.enabled,
                    }
                    source.status = "connecting"
                    source.last_error = None
                    db.commit()
                external_room_id = source_snapshot["external_room_id"]
                source_obj = type("Source", (), source_snapshot)()
                try:
                    timeout = httpx.Timeout(20.0, connect=10.0, read=None)
                    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                        await self._connect(client, source_obj)
                        exit_state = await self._consume_with_status(client, source_obj)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    message = str(exc)[:1000]
                    logger.warning("Douyin collector {} stopped: {}", source_id, message)
                    enabled = self._update_source(source_id, status="error", last_error=message)
                    if not enabled:
                        return
                    await asyncio.sleep(settings.dyhub_reconnect_seconds)
                else:
                    if exit_state == "error":
                        await self._disconnect(external_room_id)
                    if exit_state in {"ended", "waiting", "error"}:
                        enabled = self._update_source(source_id, status=exit_state)
                    else:
                        enabled = self._update_source(source_id, status="reconnecting")
                    if not enabled:
                        return
                    await asyncio.sleep(max(60, settings.dyhub_reconnect_seconds) if exit_state in {"ended", "waiting"} else settings.dyhub_reconnect_seconds)
        except asyncio.CancelledError:
            await self._disconnect(external_room_id)
            self._update_source(source_id, status="stopped")
            raise
        finally:
            self._tasks.pop(source_id, None)


collector_manager = DouyinCollectorManager()
