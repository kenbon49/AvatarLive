"""Douyin OAuth credentials and live-play data bindings."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base
from .live_room import utc_now


class DouyinOAuthState(Base):
    __tablename__ = "douyin_oauth_states"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    redirect_uri: Mapped[str] = mapped_column(String(1000))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DouyinConnection(Base):
    __tablename__ = "douyin_connections"
    __table_args__ = (UniqueConstraint("owner_id", "open_id", name="uq_douyin_connections_owner_open_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    open_id: Mapped[str] = mapped_column(String(200), index=True)
    access_token_ciphertext: Mapped[str] = mapped_column(Text)
    refresh_token_ciphertext: Mapped[str] = mapped_column(Text)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scopes: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class DouyinLiveBinding(Base):
    __tablename__ = "douyin_live_bindings"
    __table_args__ = (
        UniqueConstraint("owner_id", "live_room_id", name="uq_douyin_live_bindings_owner_room"),
        Index("ix_douyin_live_bindings_roomid", "roomid"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    live_room_id: Mapped[str] = mapped_column(String(36), ForeignKey("live_rooms.id", ondelete="CASCADE"), index=True)
    roomid: Mapped[str] = mapped_column(String(120))
    appid: Mapped[str] = mapped_column(String(200))
    access_token_ciphertext: Mapped[str] = mapped_column(Text)
    callback_secret_ciphertext: Mapped[str] = mapped_column(Text)
    live_run_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("live_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="enabled", index=True)
    task_status: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
