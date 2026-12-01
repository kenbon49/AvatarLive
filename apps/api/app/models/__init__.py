"""Database models imported by Alembic metadata discovery."""

from .live_room import LiveRoom, LiveRoomMedia, LiveRoomPlaybackSession
from .live_room_data_source import LiveRoomDataSource
from .live_run import LiveRun, LiveRunTarget
from .platform_connection import PlatformConnection
from .live_library import LiveRoomProduct, LiveRoomProductSelection, LiveRoomScriptLibrary, Product
from .platform_event import PlatformLiveEvent
from .douyin import DouyinConnection, DouyinLiveBinding, DouyinOAuthState
from .account import (
    ApiUsage,
    CreditLedgerEntry,
    LoginSession,
    PlatformFundingAccount,
    PlatformFundingEntry,
    ProviderBalanceSnapshot,
    SettingAudit,
    SystemSetting,
    User,
    UserAdminAudit,
)

__all__ = [
    "LiveRoom",
    "LiveRoomMedia",
    "LiveRoomDataSource",
    "LiveRun",
    "LiveRunTarget",
    "PlatformConnection",
    "LiveRoomProduct",
    "LiveRoomProductSelection",
    "LiveRoomScriptLibrary",
    "Product",
    "PlatformLiveEvent",
    # Kept in metadata so existing installations can drop/upgrade the
    # historical tables cleanly. The old OAuth API is no longer mounted.
    "DouyinOAuthState",
    "DouyinConnection",
    "DouyinLiveBinding",
    "User",
    "LoginSession",
    "SystemSetting",
    "SettingAudit",
    "UserAdminAudit",
    "CreditLedgerEntry",
    "ApiUsage",
    "PlatformFundingAccount",
    "PlatformFundingEntry",
    "ProviderBalanceSnapshot",
]
