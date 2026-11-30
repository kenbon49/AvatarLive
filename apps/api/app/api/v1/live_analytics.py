"""Owner-scoped reports over data recorded by the live console."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ...db.session import get_db
from ...models.account import User
from ...models.live_room import LiveRoom, LiveRoomPlaybackSession
from ...models.live_run import LiveRun, LiveRunTarget
from ...models.platform_event import PlatformLiveEvent
from ...security.accounts import require_user


router = APIRouter(prefix="/live-analytics", tags=["live analytics"])
REPORT_ZONE = timezone(timedelta(hours=8))


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def bucket_date(value: datetime, days: int) -> str:
    day = aware(value).astimezone(REPORT_ZONE).date()
    if days == 365:
        return day.strftime("%Y-%m")
    if days == 90:
        day -= timedelta(days=day.weekday())
    return day.isoformat()


def trend_buckets(start: datetime, end: datetime, days: int) -> list[dict]:
    cursor = start.astimezone(REPORT_ZONE).date()
    last = end.astimezone(REPORT_ZONE).date()
    buckets: list[dict] = []
    seen: set[str] = set()
    while cursor <= last:
        key = bucket_date(datetime.combine(cursor, time.min, tzinfo=REPORT_ZONE), days)
        if key not in seen:
            buckets.append({"key": key, "runs": 0})
            seen.add(key)
        cursor += timedelta(days=1)
    return buckets


@router.get("/report")
def report(
    days: int = Query(default=30),
    room_id: str | None = Query(default=None, alias="roomId"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
) -> dict:
    if days not in {7, 30, 90, 365}:
        raise HTTPException(status_code=422, detail="days must be 7, 30, 90 or 365")
    now = datetime.now(timezone.utc)
    start_day = now.astimezone(REPORT_ZONE).date() - timedelta(days=days - 1)
    since = datetime.combine(start_day, time.min, tzinfo=REPORT_ZONE).astimezone(timezone.utc)
    owner_filter = or_(LiveRoom.owner_id == user.id, LiveRoom.owner_id.is_(None)) if user.role == "admin" else LiveRoom.owner_id == user.id
    owned_rooms = db.execute(select(LiveRoom.id, LiveRoom.name).where(owner_filter).order_by(LiveRoom.name, LiveRoom.id)).all()
    if room_id and not any(room.id == room_id for room in owned_rooms):
        raise HTTPException(status_code=404, detail="live room not found")
    rooms = [room for room in owned_rooms if not room_id or room.id == room_id]
    room_ids = [room.id for room in rooms]
    names = {room.id: room.name for room in rooms}
    runs = db.execute(
        select(LiveRun.id, LiveRun.live_room_id, LiveRun.status, LiveRun.started_at, LiveRun.stopped_at)
        .where(LiveRun.live_room_id.in_(room_ids), LiveRun.started_at >= since, LiveRun.started_at <= now)
        .order_by(LiveRun.started_at.desc(), LiveRun.id.desc())
    ).all() if room_ids else []

    by_room: dict[str, dict] = {
        room.id: {"id": room.id, "name": room.name, "runs": 0, "durationSeconds": 0, "receivedEvents": 0}
        for room in rooms
    }
    trend = trend_buckets(since, now, days)
    trend_by_key = {item["key"]: item for item in trend}
    completed_runs = 0
    completed_duration = 0
    active_runs = 0
    for run in runs:
        by_room[run.live_room_id]["runs"] += 1
        trend_by_key[bucket_date(run.started_at, days)]["runs"] += 1
        if run.status in {"preparing", "ready", "starting", "live", "stopping"}:
            active_runs += 1
        if run.stopped_at:
            completed_runs += 1
            seconds = max(0, int((aware(run.stopped_at) - aware(run.started_at)).total_seconds()))
            completed_duration += seconds
            by_room[run.live_room_id]["durationSeconds"] += seconds

    targets = db.execute(
        select(LiveRunTarget.live_run_id, LiveRunTarget.platform_label)
        .join(LiveRun, LiveRun.id == LiveRunTarget.live_run_id)
        .where(LiveRun.live_room_id.in_(room_ids), LiveRun.started_at >= since, LiveRun.started_at <= now, LiveRunTarget.started_at.is_not(None), LiveRunTarget.started_at <= now)
    ).all() if runs else []
    target_counts = Counter(target.platform_label for target in targets)
    target_labels: dict[str, set[str]] = defaultdict(set)
    for target in targets:
        target_labels[target.live_run_id].add(target.platform_label)

    preview_count = 0
    preview_duration_ms = 0
    event_counts: dict[str, dict] = {}
    source_counts: Counter[str] = Counter()
    received_events = 0
    if room_ids:
        preview_rows = db.execute(
            select(func.count(), func.coalesce(func.sum(LiveRoomPlaybackSession.duration_ms), 0))
            .where(LiveRoomPlaybackSession.live_room_id.in_(room_ids), LiveRoomPlaybackSession.started_at >= since, LiveRoomPlaybackSession.started_at <= now)
        ).one()
        preview_count, preview_duration_ms = int(preview_rows[0]), int(preview_rows[1])
        event_rows = db.execute(
            select(
                PlatformLiveEvent.live_room_id,
                PlatformLiveEvent.platform,
                PlatformLiveEvent.event_type,
                func.count(),
                func.coalesce(func.sum(PlatformLiveEvent.quantity), 0),
            )
            .where(PlatformLiveEvent.live_room_id.in_(room_ids), PlatformLiveEvent.received_at >= since, PlatformLiveEvent.received_at <= now)
            .group_by(PlatformLiveEvent.live_room_id, PlatformLiveEvent.platform, PlatformLiveEvent.event_type)
        ).all()
        for event_room_id, platform, event_type, count, quantity in event_rows:
            count = int(count)
            received_events += count
            by_room[event_room_id]["receivedEvents"] += count
            source_counts[platform] += count
            item = event_counts.setdefault(event_type, {"type": event_type, "events": 0, "quantity": 0})
            item["events"] += count
            item["quantity"] += int(quantity)

    return {
        "periodDays": days,
        "generatedAt": now.isoformat(),
        "timeZone": "Asia/Shanghai",
        "rooms": [{"id": room.id, "name": room.name} for room in owned_rooms],
        "summary": {
            "roomCount": len(rooms),
            "startedRuns": len(runs),
            "activeRuns": active_runs,
            "completedRuns": completed_runs,
            "completedDurationSeconds": completed_duration,
            "targetStarts": len(targets),
            "previewSessions": preview_count,
            "previewDurationSeconds": preview_duration_ms // 1000,
            "receivedEvents": received_events,
        },
        "trend": trend,
        "platforms": [{"label": label, "starts": count} for label, count in target_counts.most_common()],
        "eventTypes": sorted(event_counts.values(), key=lambda item: (-item["events"], item["type"])),
        "eventSources": [{"platform": label, "events": count} for label, count in source_counts.most_common()],
        "roomStats": sorted(by_room.values(), key=lambda item: (-item["runs"], item["name"])),
        "recentRuns": [
            {
                "id": run.id,
                "roomName": names[run.live_room_id],
                "status": run.status,
                "startedAt": aware(run.started_at).isoformat(),
                "durationSeconds": max(0, int((aware(run.stopped_at) - aware(run.started_at)).total_seconds())) if run.stopped_at else None,
                "platforms": sorted(target_labels[run.id]),
            }
            for run in runs[:10]
        ],
    }
