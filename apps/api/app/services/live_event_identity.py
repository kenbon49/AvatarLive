"""Identify live-event actors when a platform masks its user IDs."""

from __future__ import annotations


MASKED_DOUYIN_USER_IDS = frozenset({"0", "111111"})


def actor_id(platform: str, primary_id: str | None, secondary_id: str | None = None) -> str | None:
    primary = (primary_id or "").strip()
    if platform == "douyin" and primary in MASKED_DOUYIN_USER_IDS:
        primary = ""
    return primary or (secondary_id or "").strip() or None


def actor_identity(platform: str, primary_id: str | None, name: str | None) -> tuple[str, str] | None:
    identifier = actor_id(platform, primary_id)
    display_name = (name or "").strip()
    if identifier:
        return f"id:{identifier}", display_name or f"用户 {identifier[-8:]}"
    if display_name:
        return f"name:{display_name}", display_name
    return None
