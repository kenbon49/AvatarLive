"""Owner-scoped audience and market reports built from normalized live events."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ...db.session import get_db
from ...models.account import User
from ...models.live_room import LiveRoom
from ...models.live_run import LiveRun
from ...models.live_room_data_source import LiveRoomDataSource
from ...models.platform_event import PlatformLiveEvent
from ...security.accounts import require_user
from ...services.live_event_identity import actor_identity


router = APIRouter(prefix="/business-analytics", tags=["business analytics"])
REPORT_ZONE = timezone(timedelta(hours=8))
PERIODS = {7, 30, 90, 365}
EVENT_LABELS = {
    "comment": "评论",
    "viewer_enter": "进入直播间",
    "follow": "关注",
    "like": "点赞",
    "gift": "礼物",
    "order": "订单",
    "product_click": "商品点击",
    "system": "系统事件",
}
PRODUCT_NAME_KEYS = ("productName", "product_name", "itemName", "item_name", "goodsName", "goods_name")
STOP_WORDS = {
    "这个", "那个", "可以", "怎么", "什么", "有没有", "多少", "真的", "还是", "我们", "你们",
    "直播", "商品", "东西", "一下", "一个", "请问", "想要", "购买", "看看", "支持", "现在",
}


@router.get("/overview")
def overview(db: Session = Depends(get_db), user: User = Depends(require_user)) -> dict:
    """Cumulative cross-room totals used by the service drawer."""
    owner_filter = (
        or_(LiveRoom.owner_id == user.id, LiveRoom.owner_id.is_(None))
        if user.role == "admin" else LiveRoom.owner_id == user.id
    )
    rooms = db.execute(select(LiveRoom.id, LiveRoom.name).where(owner_filter).order_by(LiveRoom.name, LiveRoom.id)).all()
    room_ids = [room.id for room in rooms]
    by_room = {
        room.id: {
            "id": room.id,
            "name": room.name,
            "startedRuns": 0,
            "durationSeconds": 0,
            "receivedEvents": 0,
            "interactiveUsers": 0,
            "comments": 0,
            "likes": 0,
            "gifts": 0,
            "follows": 0,
            "viewerEnters": 0,
            "productClicks": 0,
            "orders": 0,
            "actorIds": set(),
        }
        for room in rooms
    }
    now = datetime.now(timezone.utc)
    for run in db.execute(select(LiveRun.live_room_id, LiveRun.started_at, LiveRun.stopped_at).where(LiveRun.live_room_id.in_(room_ids))).all() if room_ids else []:
        item = by_room[run.live_room_id]
        item["startedRuns"] += 1
        if run.started_at:
            end = run.stopped_at or now
            item["durationSeconds"] += max(0, int((aware(end) - aware(run.started_at)).total_seconds()))
    for event in db.scalars(select(PlatformLiveEvent).where(PlatformLiveEvent.live_room_id.in_(room_ids))) if room_ids else []:
        item = by_room[event.live_room_id]
        item["receivedEvents"] += 1
        identity = actor(event)
        if identity:
            item["actorIds"].add(identity[0])
        label = {
            "comment": "comments",
            "like": "likes",
            "gift": "gifts",
            "follow": "follows",
            "viewer_enter": "viewerEnters",
            "product_click": "productClicks",
            "order": "orders",
        }.get(event.event_type)
        if label:
            item[label] += max(1, int(event.quantity or 1)) if event.event_type == "like" else 1
    source_rows = list(db.scalars(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id.in_(room_ids)))) if room_ids else []
    source_status = Counter(source.status for source in source_rows)
    for item in by_room.values():
        item["interactiveUsers"] = len(item.pop("actorIds"))
    room_stats = list(by_room.values())
    totals = {key: sum(item[key] for item in room_stats) for key in (
        "startedRuns", "durationSeconds", "receivedEvents", "comments", "likes", "gifts", "follows",
        "viewerEnters", "productClicks", "orders", "interactiveUsers",
    )}
    totals["roomCount"] = len(room_stats)
    return {
        "generatedAt": now.isoformat(),
        "summary": totals,
        "rooms": room_stats,
        "sourceStatus": dict(source_status),
    }


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def period_bounds(days: int) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start_day = now.astimezone(REPORT_ZONE).date() - timedelta(days=days - 1)
    since = datetime.combine(start_day, time.min, tzinfo=REPORT_ZONE).astimezone(timezone.utc)
    return since, now


def bucket_date(value: datetime, days: int) -> str:
    current = aware(value).astimezone(REPORT_ZONE).date()
    if days == 365:
        return current.strftime("%Y-%m")
    if days == 90:
        current -= timedelta(days=current.weekday())
    return current.isoformat()


def trend_buckets(start: datetime, end: datetime, days: int) -> list[str]:
    cursor = start.astimezone(REPORT_ZONE).date()
    last = end.astimezone(REPORT_ZONE).date()
    keys: list[str] = []
    seen: set[str] = set()
    while cursor <= last:
        key = bucket_date(datetime.combine(cursor, time.min, tzinfo=REPORT_ZONE), days)
        if key not in seen:
            keys.append(key)
            seen.add(key)
        cursor += timedelta(days=1)
    return keys


def owned_rooms(db: Session, user: User, room_id: str | None) -> tuple[list[tuple[str, str]], list[str], dict[str, str]]:
    owner_filter = (
        or_(LiveRoom.owner_id == user.id, LiveRoom.owner_id.is_(None))
        if user.role == "admin"
        else LiveRoom.owner_id == user.id
    )
    rows = db.execute(
        select(LiveRoom.id, LiveRoom.name).where(owner_filter).order_by(LiveRoom.name, LiveRoom.id)
    ).all()
    if room_id and not any(row.id == room_id for row in rows):
        raise HTTPException(status_code=404, detail="live room not found")
    rooms = [(row.id, row.name) for row in rows if not room_id or row.id == room_id]
    room_ids = [room[0] for room in rooms]
    return rooms, room_ids, {room_id: name for room_id, name in rooms}


def events_for(db: Session, room_ids: list[str], since: datetime, now: datetime) -> list[PlatformLiveEvent]:
    if not room_ids:
        return []
    return list(db.scalars(
        select(PlatformLiveEvent)
        .where(
            PlatformLiveEvent.live_room_id.in_(room_ids),
            PlatformLiveEvent.received_at >= since,
            PlatformLiveEvent.received_at <= now,
        )
        .order_by(PlatformLiveEvent.received_at.asc(), PlatformLiveEvent.id.asc())
    ).all())


def actor(event: PlatformLiveEvent) -> tuple[str, str] | None:
    return actor_identity(event.platform, event.actor_id, event.actor_name)


def event_label(event_type: str) -> str:
    return EVENT_LABELS.get(event_type, event_type)


def product_name(event: PlatformLiveEvent) -> str | None:
    data = event.data if isinstance(event.data, dict) else {}
    for key in PRODUCT_NAME_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return None


def topic_tokens(text: str) -> list[str]:
    # Keep this intentionally transparent: insights are based on stored comments,
    # without sending customer content to an external model.
    tokens = re.findall(r"[\u4e00-\u9fff]{2,12}|[A-Za-z][A-Za-z0-9_-]{2,24}", text)
    return [token for token in tokens if token not in STOP_WORDS]


def validate_days(days: int) -> None:
    if days not in PERIODS:
        raise HTTPException(status_code=422, detail="days must be 7, 30, 90 or 365")


@router.get("/user-report")
def user_report(
    days: int = Query(default=30),
    room_id: str | None = Query(default=None, alias="roomId"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
) -> dict:
    validate_days(days)
    since, now = period_bounds(days)
    rooms, room_ids, names = owned_rooms(db, user, room_id)
    events = events_for(db, room_ids, since, now)
    users: dict[str, dict] = {}
    event_type_users: dict[str, set[str]] = defaultdict(set)
    trend_users: dict[str, set[str]] = defaultdict(set)
    trend_events: Counter[str] = Counter()
    event_counts: Counter[str] = Counter()
    anonymous_events = 0
    for event in events:
        event_counts[event.event_type] += 1
        key_and_name = actor(event)
        bucket = bucket_date(event.received_at, days)
        trend_events[bucket] += 1
        if key_and_name is None:
            anonymous_events += 1
            continue
        key, display_name = key_and_name
        item = users.setdefault(key, {
            "key": key,
            "name": display_name,
            "events": 0,
            "quantity": 0,
            "eventTypes": Counter(),
            "rooms": set(),
            "lastSeenAt": event.received_at,
        })
        item["name"] = display_name or item["name"]
        item["events"] += 1
        item["quantity"] += max(1, int(event.quantity or 1))
        item["eventTypes"][event.event_type] += 1
        item["rooms"].add(names.get(event.live_room_id, ""))
        item["lastSeenAt"] = max(item["lastSeenAt"], event.received_at)
        event_type_users[event.event_type].add(key)
        trend_users[bucket].add(key)

    identified_users = len(users)
    engaged_users = len({key for key, item in users.items() if any(
        event_type != "viewer_enter" for event_type in item["eventTypes"]
    )})
    returning_users = sum(item["events"] > 1 for item in users.values())
    trend = [
        {"key": key, "users": len(trend_users[key]), "events": trend_events[key]}
        for key in trend_buckets(since, now, days)
    ]
    user_rows = sorted(users.values(), key=lambda item: (-item["events"], -item["quantity"], item["name"]))
    top_users = [
        {
            "name": item["name"],
            "events": item["events"],
            "quantity": item["quantity"],
            "rooms": sorted(room for room in item["rooms"] if room),
            "eventTypes": [
                {"type": event_type, "label": event_label(event_type), "events": count}
                for event_type, count in item["eventTypes"].most_common()
            ],
            "lastSeenAt": aware(item["lastSeenAt"]).isoformat(),
        }
        for item in user_rows[:10]
    ]
    return {
        "periodDays": days,
        "generatedAt": now.isoformat(),
        "timeZone": "Asia/Shanghai",
        "rooms": [{"id": room_id, "name": name} for room_id, name in rooms],
        "summary": {
            "identifiedUsers": identified_users,
            "returningUsers": returning_users,
            "engagedUsers": engaged_users,
            "engagementRate": round(engaged_users / identified_users * 100, 1) if identified_users else 0,
            "events": len(events),
            "comments": event_counts["comment"],
            "anonymousEvents": anonymous_events,
        },
        "trend": trend,
        "eventTypes": [
            {
                "type": event_type,
                "label": event_label(event_type),
                "events": count,
                "users": len(event_type_users[event_type]),
            }
            for event_type, count in event_counts.most_common()
        ],
        "topUsers": top_users,
    }


@router.get("/market-report")
def market_report(
    days: int = Query(default=30),
    room_id: str | None = Query(default=None, alias="roomId"),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
) -> dict:
    validate_days(days)
    since, now = period_bounds(days)
    rooms, room_ids, _ = owned_rooms(db, user, room_id)
    events = events_for(db, room_ids, since, now)
    event_counts: Counter[str] = Counter()
    platform_counts: Counter[str] = Counter()
    platform_users: dict[str, set[str]] = defaultdict(set)
    trend: dict[str, dict] = defaultdict(lambda: {"events": 0, "orders": 0, "productClicks": 0, "comments": 0})
    product_rows: dict[str, dict] = {}
    topic_counts: Counter[str] = Counter()
    comment_samples: dict[str, dict] = {}
    unique_users: set[str] = set()
    for event in events:
        event_counts[event.event_type] += 1
        platform_counts[event.platform] += 1
        key_and_name = actor(event)
        if key_and_name:
            unique_users.add(key_and_name[0])
            platform_users[event.platform].add(key_and_name[0])
        bucket = bucket_date(event.received_at, days)
        trend[bucket]["events"] += 1
        if event.event_type == "order":
            trend[bucket]["orders"] += max(1, int(event.quantity or 1))
        elif event.event_type == "product_click":
            trend[bucket]["productClicks"] += max(1, int(event.quantity or 1))
        elif event.event_type == "comment":
            trend[bucket]["comments"] += 1
            text = (event.content or "").strip()
            for token in topic_tokens(text):
                topic_counts[token] += 1
            if text:
                sample = comment_samples.setdefault(text, {"text": text, "count": 0, "users": set()})
                sample["count"] += 1
                if key_and_name:
                    sample["users"].add(key_and_name[0])
        name = product_name(event)
        if name:
            item = product_rows.setdefault(name, {"name": name, "events": 0, "clicks": 0, "orders": 0, "quantity": 0, "users": set()})
            item["events"] += 1
            item["quantity"] += max(1, int(event.quantity or 1))
            if event.event_type == "product_click":
                item["clicks"] += 1
            if event.event_type == "order":
                item["orders"] += max(1, int(event.quantity or 1))
            if key_and_name:
                item["users"].add(key_and_name[0])

    trend_rows = [
        {"key": key, **trend[key]}
        for key in trend_buckets(since, now, days)
    ]
    product_stats = [
        {"name": item["name"], "events": item["events"], "clicks": item["clicks"], "orders": item["orders"], "quantity": item["quantity"], "users": len(item["users"])}
        for item in sorted(product_rows.values(), key=lambda item: (-item["clicks"], -item["orders"], item["name"]))[:10]
    ]
    topics = [
        {"term": term, "mentions": count}
        for term, count in topic_counts.most_common(12)
    ]
    comments = [
        {"text": item["text"], "mentions": item["count"], "users": len(item["users"])}
        for item in sorted(comment_samples.values(), key=lambda item: (-item["count"], item["text"]))[:8]
    ]
    orders = event_counts["order"]
    product_clicks = event_counts["product_click"]
    recommendations: list[str] = []
    if product_clicks and not orders:
        recommendations.append("已有商品点击但暂无订单事件，建议接入订单回传并核对商品标识。")
    elif orders and product_clicks:
        recommendations.append(f"商品点击到订单事件的观测转化率为 {orders / product_clicks * 100:.1f}%，可按商品拆分复盘。")
    if topics:
        recommendations.append(f"评论中反复出现「{topics[0]['term']}」，建议补充对应话术和商品 FAQ。")
    if not recommendations:
        recommendations.append("当前周期暂无足够的商品或评论事件，接入平台事件后会自动生成洞察。")
    return {
        "periodDays": days,
        "generatedAt": now.isoformat(),
        "timeZone": "Asia/Shanghai",
        "rooms": [{"id": room_id, "name": name} for room_id, name in rooms],
        "summary": {
            "events": len(events),
            "uniqueUsers": len(unique_users),
            "comments": event_counts["comment"],
            "follows": event_counts["follow"],
            "likes": sum(max(1, int(event.quantity or 1)) for event in events if event.event_type == "like"),
            "gifts": event_counts["gift"],
            "productClicks": product_clicks,
            "orders": orders,
            "observedConversionRate": round(orders / product_clicks * 100, 1) if product_clicks else 0,
        },
        "trend": trend_rows,
        "platforms": [
            {"platform": platform, "events": count, "users": len(platform_users[platform])}
            for platform, count in platform_counts.most_common()
        ],
        "eventTypes": [
            {"type": event_type, "label": event_label(event_type), "events": count}
            for event_type, count in event_counts.most_common()
        ],
        "products": product_stats,
        "topics": topics,
        "comments": comments,
        "recommendations": recommendations,
        "dataScope": [
            "只统计已进入系统的互动、商品点击和订单事件。",
            "观测转化率不是平台全量成交率；没有订单回传时不会推算 GMV。",
            "评论话题使用本地词频统计，原文不会发送到外部服务。",
        ],
    }
