"""CRUD endpoints for persistent live-room control-console drafts."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import Response as MediaResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...db.session import get_db
from ...repositories import live_rooms as repository
from ...schemas.live_room import (
    LiveRoomCopy,
    LiveRoomConfig,
    LiveRoomCreate,
    LiveRoomLayerChanges,
    LiveRoomLayerItem,
    LiveRoomPatch,
    LiveRoomResponse,
    LiveRoomScene,
    LiveRoomSaveResponse,
    LiveRoomSummary,
    LiveRoomUpdate,
)
from ...models.account import User
from ...models.live_room import LiveRoomMedia, LiveRoomPlaybackSession, utc_now
from ...models.live_room_data_source import LiveRoomDataSource
from ...models.live_run import LiveRun
from ...schemas.live_room_data_source import LiveRoomDataSourceResponse
from ...services.douyin_collector import collector_manager, extract_douyin_room_id
from ...security.accounts import owns, require_user
from ...services.live_room_media import externalize_room_media, materialize_existing_room

router = APIRouter(prefix="/live-rooms", tags=["live rooms"])

LAYER_FIELD_NAMES = {
    field.alias or name
    for name, field in LiveRoomLayerItem.model_fields.items()
}


def require_room(db: Session, room_id: str, user: User | None = None):
    room = repository.get_live_room(db, room_id)
    if room is None or (user is not None and not owns(room.owner_id, user)):
        raise HTTPException(status_code=404, detail="live room not found")
    return room


def invalid_patch(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


def apply_layer_changes(config: dict, changes: LiveRoomLayerChanges) -> None:
    layers = [dict(layer) for layer in config.get("layers", [])]
    ids = [str(layer.get("id", "")) for layer in layers]
    if len(ids) != len(set(ids)):
        raise invalid_patch("saved layer IDs must be unique")

    delete_ids = changes.delete_ids
    if len(delete_ids) != len(set(delete_ids)):
        raise invalid_patch("deleteIds must not contain duplicates")
    delete_set = set(delete_ids)
    unknown_deletes = delete_set - set(ids)
    if unknown_deletes:
        raise invalid_patch(f"cannot delete unknown layers: {', '.join(sorted(unknown_deletes))}")
    layers = [layer for layer in layers if layer["id"] not in delete_set]

    by_id = {layer["id"]: layer for layer in layers}
    upsert_ids = [layer.id for layer in changes.upsert]
    if len(upsert_ids) != len(set(upsert_ids)):
        raise invalid_patch("upsert must contain each layer at most once")
    for layer in changes.upsert:
        value = layer.model_dump(mode="json", by_alias=True, exclude_none=True)
        if layer.id in by_id:
            index = next(index for index, item in enumerate(layers) if item["id"] == layer.id)
            layers[index] = value
        else:
            layers.append(value)
        by_id[layer.id] = value

    patch_ids = [patch.id for patch in changes.patches]
    if len(patch_ids) != len(set(patch_ids)):
        raise invalid_patch("patches must contain each layer at most once")
    for patch in changes.patches:
        layer = by_id.get(patch.id)
        if layer is None:
            raise invalid_patch(f"cannot patch unknown layer: {patch.id}")
        unknown_fields = set(patch.changes) - LAYER_FIELD_NAMES
        if unknown_fields:
            raise invalid_patch(f"unknown layer fields: {', '.join(sorted(unknown_fields))}")
        if "id" in patch.changes:
            raise invalid_patch("layer IDs cannot be changed")
        for field, value in patch.changes.items():
            if value is None:
                layer.pop(field, None)
            else:
                layer[field] = value

    if changes.order is not None:
        if len(changes.order) != len(set(changes.order)):
            raise invalid_patch("layer order must not contain duplicates")
        if set(changes.order) != set(by_id):
            raise invalid_patch("layer order must contain every saved layer exactly once")
        layers = [by_id[layer_id] for layer_id in changes.order]
    config["layers"] = layers


def merge_config_changes(current: dict, payload: LiveRoomPatch) -> dict:
    config = dict(current)
    changes = payload.changes
    if changes is None:
        return config
    config.update(changes.model_dump(
        mode="json",
        by_alias=True,
        exclude_unset=True,
        exclude={"layers"},
    ))
    if changes.layers is not None:
        apply_layer_changes(config, changes.layers)
    try:
        return LiveRoomConfig.model_validate(config).model_dump(mode="json", by_alias=True)
    except ValidationError as exc:
        detail = [
            {
                "loc": ["config", *error.get("loc", ())],
                "msg": error.get("msg", "invalid value"),
                "type": error.get("type", "validation_error"),
            }
            for error in exc.errors()
        ]
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail) from exc


def sync_data_source(db: Session, room_id: str, config: dict) -> LiveRoomDataSource | None:
    """Keep the runtime collector row in sync with the room draft."""
    source_url = (config.get("douyinLiveUrl") or "").strip()
    enabled = bool(config.get("douyinCollectEnabled")) and bool(source_url)
    source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == room_id))
    if not source_url:
        if source is not None:
            source.enabled = False
            source.status = "stopped"
            source.updated_at = utc_now()
        return source
    external_room_id = extract_douyin_room_id(source_url)
    changed = source is None or source.external_room_id != external_room_id or source.source_url != source_url
    if source is None:
        source = LiveRoomDataSource(
            live_room_id=room_id,
            platform="douyin",
            source_url=source_url,
            external_room_id=external_room_id,
            status="stopped",
            enabled=enabled,
        )
        db.add(source)
        db.flush()
    else:
        source.source_url = source_url
        source.external_room_id = external_room_id
        source.enabled = enabled
        source.updated_at = utc_now()
        if not enabled:
            source.status = "stopped"
        elif changed:
            source.status = "connecting"
    return source


def update_collector_after_save(source: LiveRoomDataSource | None, *, previous_room_id: str | None = None) -> None:
    if source is None:
        return
    if source.enabled:
        if previous_room_id and previous_room_id != source.external_room_id:
            collector_manager.request_restart(source.id)
            collector_manager.request_disconnect_room(previous_room_id)
        else:
            collector_manager.request_start(source.id)
    else:
        collector_manager.request_stop(source.id)


def validate_data_source_config(config: dict) -> None:
    source_url = (config.get("douyinLiveUrl") or "").strip()
    if source_url:
        try:
            extract_douyin_room_id(source_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


def source_response(source: LiveRoomDataSource | None, room_id: str) -> dict:
    if source is None:
        return {
            "id": "",
            "live_room_id": room_id,
            "platform": "douyin",
            "source_url": "",
            "external_room_id": "",
            "status": "unconfigured",
            "enabled": False,
            "last_error": None,
            "last_event_at": None,
            "received_events": 0,
            "updated_at": utc_now(),
        }
    return source


@router.get("", response_model=list[LiveRoomResponse], response_model_exclude_none=True)
def list_rooms(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
) -> list:
    return repository.list_live_rooms(db, owner_id=user.id, offset=offset, limit=limit)


@router.get("/summaries", response_model=list[LiveRoomSummary])
def list_room_summaries(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
) -> list[dict]:
    return repository.list_live_room_summaries(db, owner_id=user.id, offset=offset, limit=limit)


def require_playback_session(db: Session, session_id: str, user: User) -> LiveRoomPlaybackSession:
    session = db.scalar(select(LiveRoomPlaybackSession).where(LiveRoomPlaybackSession.id == session_id).with_for_update())
    if session is None:
        raise HTTPException(status_code=404, detail="playback session not found")
    require_room(db, session.live_room_id, user)
    return session


def update_playback_session(db: Session, session: LiveRoomPlaybackSession, *, stop: bool = False) -> None:
    if session.stopped_at is not None:
        return
    now = utc_now()
    last_seen = session.last_seen_at
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=now.tzinfo)
    session.duration_ms += min(max(int((now - last_seen).total_seconds() * 1000), 0), 30_000)
    session.last_seen_at = now
    if stop:
        session.stopped_at = now
    db.commit()


@router.post("/{room_id}/playback-sessions", status_code=status.HTTP_201_CREATED)
def start_room_playback(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> dict[str, str]:
    require_room(db, room_id, user)
    now = utc_now()
    session = LiveRoomPlaybackSession(live_room_id=room_id, started_at=now, last_seen_at=now)
    db.add(session)
    db.commit()
    db.refresh(session)
    return {"id": session.id}


@router.post("/playback-sessions/{session_id}/heartbeat")
def heartbeat_room_playback(session_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> dict[str, str]:
    session = require_playback_session(db, session_id, user)
    update_playback_session(db, session)
    return {"id": session.id}


@router.post("/playback-sessions/{session_id}/stop")
def stop_room_playback(session_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> dict[str, str]:
    session = require_playback_session(db, session_id, user)
    update_playback_session(db, session, stop=True)
    return {"id": session.id}


@router.get("/media/{media_id}")
def get_room_media(media_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> MediaResponse:
    media = db.get(LiveRoomMedia, media_id)
    if media is None or not owns(media.owner_id, user):
        raise HTTPException(status_code=404, detail="live room media not found")
    return MediaResponse(
        content=media.data,
        media_type=media.content_type,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "",
    response_model=LiveRoomResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
def create_room(payload: LiveRoomCreate, db: Session = Depends(get_db), user: User = Depends(require_user)):
    config, _ = externalize_room_media(db, user.id, payload.config.model_dump(mode="json", by_alias=True))
    validate_data_source_config(config)
    room = repository.create_live_room(
        db,
        name=payload.name,
        config=config,
        owner_id=user.id,
    )
    source = sync_data_source(db, room.id, config)
    db.commit()
    db.refresh(room)
    update_collector_after_save(source)
    return room


@router.get("/{room_id}", response_model=LiveRoomResponse, response_model_exclude_none=True)
def get_room(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    if materialize_existing_room(db, room):
        db.commit()
        db.refresh(room)
    return room


@router.get("/{room_id}/scene", response_model=LiveRoomScene, response_model_exclude_none=True)
def get_room_scene(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    if materialize_existing_room(db, room):
        db.commit()
        db.refresh(room)
    return {
        "avatar_id": room.config["avatarId"],
        "selected_template_id": room.config["selectedTemplateId"],
        "selected_template_page": room.config.get("selectedTemplatePage", 0),
        "layers": room.config.get("layers", []),
    }


@router.put("/{room_id}", response_model=LiveRoomResponse, response_model_exclude_none=True)
def update_room(room_id: str, payload: LiveRoomUpdate, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    config, _ = externalize_room_media(db, room.owner_id, payload.config.model_dump(mode="json", by_alias=True))
    validate_data_source_config(config)
    try:
        updated = repository.update_live_room(
            db,
            room,
            name=payload.name,
            config=config,
            expected_version=payload.expected_version,
        )
        previous_source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == updated.id))
        previous_room_id = previous_source.external_room_id if previous_source else None
        source = sync_data_source(db, updated.id, config)
        db.commit()
        db.refresh(updated)
        update_collector_after_save(source, previous_room_id=previous_room_id)
        return updated
    except repository.LiveRoomVersionConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="live room was updated elsewhere; reload before saving",
        ) from exc


@router.patch("/{room_id}", response_model=LiveRoomSaveResponse)
def patch_room(room_id: str, payload: LiveRoomPatch, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    config, _ = externalize_room_media(db, room.owner_id, merge_config_changes(room.config, payload))
    validate_data_source_config(config)
    try:
        updated = repository.update_live_room(
            db,
            room,
            name=payload.name or room.name,
            config=config,
            expected_version=payload.expected_version,
        )
        previous_source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == updated.id))
        previous_room_id = previous_source.external_room_id if previous_source else None
        source = sync_data_source(db, updated.id, config)
        db.commit()
        db.refresh(updated)
        update_collector_after_save(source, previous_room_id=previous_room_id)
        return updated
    except repository.LiveRoomVersionConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="live room was updated elsewhere; reload before saving",
        ) from exc


@router.post(
    "/{room_id}/copy",
    response_model=LiveRoomResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
def copy_room(room_id: str, payload: LiveRoomCopy, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    materialize_existing_room(db, room)
    return repository.copy_live_room(db, room, name=payload.name)


@router.post("/{room_id}/publish", response_model=LiveRoomResponse, response_model_exclude_none=True)
def publish_room(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    return repository.publish_live_room(db, require_room(db, room_id, user))


@router.delete("/{room_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_room(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)) -> Response:
    room = require_room(db, room_id, user)
    has_run_history = db.scalar(select(LiveRun.id).where(LiveRun.live_room_id == room.id).limit(1))
    if has_run_history:
        raise HTTPException(status_code=409, detail="该直播间已有推流记录，暂不能删除")
    source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == room.id))
    if source:
        collector_manager.request_stop(source.id)
    repository.delete_live_room(db, room)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{room_id}/data-source", response_model=LiveRoomDataSourceResponse, response_model_exclude_none=True)
def get_data_source(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == room.id))
    return source_response(source, room.id)


@router.post("/{room_id}/data-source/connect", response_model=LiveRoomDataSourceResponse, response_model_exclude_none=True)
def connect_data_source(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == room.id))
    if source is None:
        raise HTTPException(status_code=409, detail="请先保存抖音直播链接")
    source.enabled = True
    source.status = "connecting"
    source.last_error = None
    source.updated_at = utc_now()
    db.commit()
    db.refresh(source)
    collector_manager.request_start(source.id)
    return source


@router.post("/{room_id}/data-source/disconnect", response_model=LiveRoomDataSourceResponse, response_model_exclude_none=True)
def disconnect_data_source(room_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    room = require_room(db, room_id, user)
    source = db.scalar(select(LiveRoomDataSource).where(LiveRoomDataSource.live_room_id == room.id))
    if source is None:
        return source_response(None, room.id)
    source.enabled = False
    source.status = "stopped"
    source.updated_at = utc_now()
    db.commit()
    db.refresh(source)
    collector_manager.request_stop(source.id)
    return source
