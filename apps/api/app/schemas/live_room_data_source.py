"""Schemas for a live room's external event collector."""

from __future__ import annotations

from datetime import datetime

from pydantic import ConfigDict, Field, field_validator

from .live_room import CamelModel


class LiveRoomDataSourceUpsert(CamelModel):
    source_url: str = Field(min_length=1, max_length=1000)
    enabled: bool = True

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("https://", "http://")):
            raise ValueError("抖音直播链接必须以 http:// 或 https:// 开头")
        return value


class LiveRoomDataSourceResponse(CamelModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    live_room_id: str
    platform: str
    source_url: str
    external_room_id: str
    status: str
    enabled: bool
    last_error: str | None = None
    last_event_at: datetime | None = None
    received_events: int = 0
    updated_at: datetime
