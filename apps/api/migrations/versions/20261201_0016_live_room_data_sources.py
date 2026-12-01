"""Add per-room Douyin live data sources."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261201_0016"
down_revision = "20261130_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "live_room_data_sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("live_room_id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=30), nullable=False),
        sa.Column("source_url", sa.String(length=1000), nullable=False),
        sa.Column("external_room_id", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_events", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["live_room_id"], ["live_rooms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("live_room_id", name="uq_live_room_data_sources_room"),
    )
    op.create_index(op.f("ix_live_room_data_sources_live_room_id"), "live_room_data_sources", ["live_room_id"])
    op.create_index(op.f("ix_live_room_data_sources_external_room_id"), "live_room_data_sources", ["external_room_id"])
    op.create_index(op.f("ix_live_room_data_sources_status"), "live_room_data_sources", ["status"])
    op.create_index(op.f("ix_live_room_data_sources_enabled"), "live_room_data_sources", ["enabled"])


def downgrade() -> None:
    op.drop_index(op.f("ix_live_room_data_sources_enabled"), table_name="live_room_data_sources")
    op.drop_index(op.f("ix_live_room_data_sources_status"), table_name="live_room_data_sources")
    op.drop_index(op.f("ix_live_room_data_sources_external_room_id"), table_name="live_room_data_sources")
    op.drop_index(op.f("ix_live_room_data_sources_live_room_id"), table_name="live_room_data_sources")
    op.drop_table("live_room_data_sources")
