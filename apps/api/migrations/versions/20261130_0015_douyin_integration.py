"""Add Douyin OAuth and live-play bindings."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261130_0015"
down_revision = "20260928_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "douyin_oauth_states",
        sa.Column("state", sa.String(length=128), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("redirect_uri", sa.String(length=1000), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=op.f("fk_douyin_oauth_states_owner_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("state", name=op.f("pk_douyin_oauth_states")),
    )
    op.create_index(op.f("ix_douyin_oauth_states_owner_id"), "douyin_oauth_states", ["owner_id"])
    op.create_index(op.f("ix_douyin_oauth_states_expires_at"), "douyin_oauth_states", ["expires_at"])

    op.create_table(
        "douyin_connections",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("open_id", sa.String(length=200), nullable=False),
        sa.Column("access_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("refresh_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("access_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scopes", sa.String(length=1000), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=op.f("fk_douyin_connections_owner_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_douyin_connections")),
        sa.UniqueConstraint("owner_id", "open_id", name="uq_douyin_connections_owner_open_id"),
    )
    op.create_index(op.f("ix_douyin_connections_owner_id"), "douyin_connections", ["owner_id"])
    op.create_index(op.f("ix_douyin_connections_open_id"), "douyin_connections", ["open_id"])
    op.create_index(op.f("ix_douyin_connections_status"), "douyin_connections", ["status"])

    op.create_table(
        "douyin_live_bindings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("live_room_id", sa.String(length=36), nullable=False),
        sa.Column("roomid", sa.String(length=120), nullable=False),
        sa.Column("appid", sa.String(length=200), nullable=False),
        sa.Column("access_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("callback_secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("live_run_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("task_status", sa.JSON(), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=op.f("fk_douyin_live_bindings_owner_id_users"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["live_room_id"], ["live_rooms.id"], name=op.f("fk_douyin_live_bindings_live_room_id_live_rooms"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["live_run_id"], ["live_runs.id"], name=op.f("fk_douyin_live_bindings_live_run_id_live_runs"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_douyin_live_bindings")),
        sa.UniqueConstraint("owner_id", "live_room_id", name="uq_douyin_live_bindings_owner_room"),
    )
    op.create_index(op.f("ix_douyin_live_bindings_owner_id"), "douyin_live_bindings", ["owner_id"])
    op.create_index(op.f("ix_douyin_live_bindings_live_room_id"), "douyin_live_bindings", ["live_room_id"])
    op.create_index(op.f("ix_douyin_live_bindings_live_run_id"), "douyin_live_bindings", ["live_run_id"])
    op.create_index(op.f("ix_douyin_live_bindings_status"), "douyin_live_bindings", ["status"])
    op.create_index("ix_douyin_live_bindings_roomid", "douyin_live_bindings", ["roomid"])


def downgrade() -> None:
    op.drop_index("ix_douyin_live_bindings_roomid", table_name="douyin_live_bindings")
    op.drop_index(op.f("ix_douyin_live_bindings_status"), table_name="douyin_live_bindings")
    op.drop_index(op.f("ix_douyin_live_bindings_live_run_id"), table_name="douyin_live_bindings")
    op.drop_index(op.f("ix_douyin_live_bindings_live_room_id"), table_name="douyin_live_bindings")
    op.drop_index(op.f("ix_douyin_live_bindings_owner_id"), table_name="douyin_live_bindings")
    op.drop_table("douyin_live_bindings")
    op.drop_index(op.f("ix_douyin_connections_status"), table_name="douyin_connections")
    op.drop_index(op.f("ix_douyin_connections_open_id"), table_name="douyin_connections")
    op.drop_index(op.f("ix_douyin_connections_owner_id"), table_name="douyin_connections")
    op.drop_table("douyin_connections")
    op.drop_index(op.f("ix_douyin_oauth_states_expires_at"), table_name="douyin_oauth_states")
    op.drop_index(op.f("ix_douyin_oauth_states_owner_id"), table_name="douyin_oauth_states")
    op.drop_table("douyin_oauth_states")
