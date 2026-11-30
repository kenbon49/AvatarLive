"""Public request/response contracts for Douyin integration."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .live_room import CamelModel


class DouyinOAuthStartResponse(CamelModel):
    authorization_url: str
    state: str
    expires_at: datetime


class DouyinConnectionResponse(CamelModel):
    id: str
    open_id: str
    scopes: list[str]
    status: str
    access_token_expires_at: datetime | None = None
    refresh_token_expires_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime


class DouyinLiveBindingCreate(CamelModel):
    live_room_id: str = Field(min_length=1, max_length=36)
    roomid: str = Field(min_length=1, max_length=120)
    appid: str = Field(min_length=1, max_length=200)
    access_token: str = Field(min_length=1, max_length=2000)
    callback_secret: str = Field(min_length=8, max_length=1000)
    live_run_id: str | None = Field(default=None, max_length=36)


class DouyinLiveBindingResponse(CamelModel):
    id: str
    live_room_id: str
    roomid: str
    appid: str
    live_run_id: str | None = None
    status: str
    task_status: dict[str, str]
    last_error: str | None = None
    callback_url: str
    created_at: datetime
    updated_at: datetime


class DouyinLiveTaskRequest(CamelModel):
    message_types: list[Literal["live_comment", "live_gift", "live_like", "live_fansclub"]] = Field(
        default_factory=lambda: ["live_comment", "live_gift", "live_like", "live_fansclub"],
        min_length=1,
        max_length=4,
    )


class DouyinLiveTaskResponse(CamelModel):
    binding: DouyinLiveBindingResponse
    results: dict[str, dict]
