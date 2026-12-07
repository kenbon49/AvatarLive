from __future__ import annotations

import base64
from hashlib import sha256
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


TEST_DIRECTORY = tempfile.TemporaryDirectory(prefix="avatarlive-live-rooms-")
os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{TEST_DIRECTORY.name}/live-rooms.sqlite3"
os.environ["PLATFORM_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(bytes(range(32))).decode("ascii")

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import Base, SessionLocal, engine
from app.core.config import settings
from app.main import app
from app.models.live_room import LiveRoom, LiveRoomMedia, LiveRoomPlaybackSession, utc_now
from app.models.live_library import LiveRoomProduct, LiveRoomProductSelection, LiveRoomScriptLibrary
from app.models.live_run import LiveRun, LiveRunTarget
from app.models.platform_connection import PlatformConnection
from app.models.platform_event import PlatformLiveEvent
from app.models.account import ApiUsage, CreditLedgerEntry, LoginSession, PlatformFundingEntry, SystemSetting, User, UserAdminAudit
from app.security.accounts import COOKIE_NAME, create_session, hash_password
from app.bootstrap_admin import main as bootstrap_admin, write_generated_credentials
from app.security.platform_secrets import decrypt_secret
from app.security.settings_store import decrypt_setting
from app.services.llm.chat import complete_litellm_chat
from app.services.llm.config import (
    LlmModelDiscoveryError, discover_litellm_models,
    get_litellm_default_model_id, resolve_litellm_model,
)
from app.services.live_runs import preflight as live_run_preflight
from app.services.live_runs import media_supervisor
from app.services.live_runs.supervisor import _output_dimensions, _source_command
from app.services.cost_pricing import deepseek_time_band, quote_llm_actual
from app.services.platforms import (
    LocalRtmpSelfTestError,
    LocalRtmpSelfTestResult,
    RtmpProbeError,
    FixedWindowRateLimiter,
    probe_rtmp_endpoint,
    sign_webhook,
    verify_webhook_signature,
    WebhookSignatureError,
    webhook_rate_limiter,
)
from app.services.douyin_collector import _map_event


def bailian_fingerprint(key, base="https://dashscope.aliyuncs.com/api/v1"):
    return sha256(f"{key}\0{base}".encode()).hexdigest()


class StubMediaProcess:
    _next_pid = 41000

    def __init__(self, command: tuple[str, ...]) -> None:
        self.command = command
        self.pid = StubMediaProcess._next_pid
        StubMediaProcess._next_pid += 1
        self.terminated = False

    def poll(self):
        return -15 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.terminated = True
        return -15

    def kill(self):
        self.terminated = True


def room_config() -> dict:
    return {
        "schemaVersion": 1,
        "avatarId": "chinese",
        "voice": {"voiceId": "professional", "speed": 1.1, "pitch": 3},
        "playbackMode": "sequence",
        "goods": [{"id": 1, "name": "测试商品", "source": "商品"}],
        "activeGoodsId": 1,
        "scripts": [
            {
                "id": 1,
                "title": "测试开场",
                "category": "开场",
                "duration": "00:12",
                "text": "欢迎进入测试直播间。",
                "state": "ready",
                "avatarVideo": {
                    "taskId": "avatar_task_0001",
                    "inputSignature": "v1-test-signature",
                    "status": "SUCCESS",
                    "videoUrl": "/aliyun-avatar-video-api/videos/avatar_task_0001/media",
                    "coverUrl": "https://example.test/avatar_task_0001.jpg",
                },
            }
        ],
        "qaItems": [{"id": 1, "question": "如何使用？", "answer": "请参考商品说明。"}],
        "selectedTemplateId": "food",
        "selectedTemplatePage": 2,
        "layers": [
            {
                "id": "host",
                "kind": "host",
                "value": "中文女",
                "sceneKey": "host",
                "x": 50,
                "y": 64,
                "width": 76,
                "height": 70,
                "rotation": 0,
                "opacity": 100,
                "chromaKeyEnabled": True,
                "chromaKeyColor": "#f8f8f8",
                "chromaKeyTolerance": 4,
                "chromaKeySoftness": 6,
            }
        ],
        "liveOptions": {
            "qa": True,
            "dynamic": True,
            "ambience": False,
            "product": True,
            "replyLimit": 5,
            "replyMode": "hybrid",
        },
        "outputConfig": {
            "resolution": "1080p",
            "frameRate": "25 fps",
            "codec": "H.264",
            "protocol": "RTMP",
        },
        "selectedPlatforms": ["美团"],
        "assets": {"image": [], "video": []},
    }


class LiveRoomApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.log_directory = Path(TEST_DIRECTORY.name) / "external-logs"
        cls.logs_patch = patch("app.services.external_api_logs.LOG_DIRECTORY", cls.log_directory)
        cls.logs_patch.start()
        Base.metadata.create_all(bind=engine)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.logs_patch.stop()
        cls.client.close()
        engine.dispose()
        TEST_DIRECTORY.cleanup()

    def setUp(self) -> None:
        shutil.rmtree(self.log_directory, ignore_errors=True)
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as db:
            admin = User(email="admin@example.com", password_hash=hash_password("test-password-1234"), role="admin", status="approved")
            db.add(admin)
            db.commit()
            db.refresh(admin)
            self.client.cookies.set(COOKIE_NAME, create_session(db, admin))
        settings.platform_webhook_secrets = json.dumps({"test-bridge": "test-webhook-secret-123456789"})
        settings.platform_webhook_rate_limit_per_minute = 600
        webhook_rate_limiter.reset()

    def post_platform_event(self, payload: dict, *, signature: str | None = None):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "X-SynLive-Timestamp": timestamp,
            "X-SynLive-Signature": signature or f"sha256={sign_webhook('test-webhook-secret-123456789', timestamp, body)}",
        }
        return self.client.post("/api/v1/platform-events/webhooks/test-bridge", content=body, headers=headers)

    def test_registration_review_login_and_resource_ownership(self) -> None:
        with TestClient(app) as anonymous:
            self.assertEqual(anonymous.get("/api/v1/live-rooms").status_code, 401)
            self.assertEqual(anonymous.get("/api/v1/admin/settings").status_code, 401)
            self.assertEqual(anonymous.get("/api/v1/admin/llm/models").status_code, 401)
            new_user = {"email": "viewer@example.com", "password": "long-password-1234"}
            self.assertEqual(anonymous.post("/api/v1/auth/register", json=new_user).status_code, 201)
            self.assertEqual(anonymous.post("/api/v1/auth/login", json=new_user).status_code, 403)
            pending = self.client.get("/api/v1/auth/pending").json()
            self.assertEqual(len(pending), 1)
            self.assertEqual(self.client.post(f"/api/v1/auth/pending/{pending[0]['id']}/approve").status_code, 200)
            logged_in = anonymous.post("/api/v1/auth/login", json=new_user)
            self.assertEqual(logged_in.status_code, 200, logged_in.text)
            anonymous.cookies.set(COOKIE_NAME, logged_in.cookies[COOKIE_NAME])
            self.assertEqual(anonymous.get("/api/v1/admin/settings").status_code, 403)
            self.assertEqual(anonymous.get("/api/v1/admin/llm/models").status_code, 403)
            self.assertEqual(anonymous.put("/api/v1/admin/llm/default-model", json={"model_id": "test-model"}).status_code, 403)
            admin_room = self.client.post("/api/v1/live-rooms", json={"name": "管理员直播间", "config": room_config()}).json()
            self.assertEqual(anonymous.get(f"/api/v1/live-rooms/{admin_room['id']}").status_code, 404)
            self.assertEqual(anonymous.get("/api/v1/live-rooms").json(), [])
            self.assertEqual(anonymous.post("/api/v1/live-rooms", json={"name": "用户直播间", "config": room_config()}).status_code, 201)
            self.assertEqual(len(anonymous.get("/api/v1/live-rooms").json()), 1)
            self.assertEqual(anonymous.post("/api/v1/auth/logout").status_code, 200)
            self.assertEqual(anonymous.get("/api/v1/live-rooms").status_code, 401)

    def test_administrator_can_login_with_username_and_email_clients_remain_compatible(self) -> None:
        with SessionLocal() as db:
            admin = db.scalar(select(User).where(User.role == "admin"))
            admin.username = "admin"
            db.commit()
        with TestClient(app) as client:
            username_login = client.post("/api/v1/auth/login", json={
                "identifier": "ADMIN", "password": "test-password-1234",
            })
            self.assertEqual(username_login.status_code, 200, username_login.text)
            self.assertEqual(username_login.json()["username"], "admin")
        with TestClient(app) as legacy_client:
            email_login = legacy_client.post("/api/v1/auth/login", json={
                "email": "admin@example.com", "password": "test-password-1234",
            })
            self.assertEqual(email_login.status_code, 200, email_login.text)

    def test_prepaid_credits_are_recharged_allocated_charged_and_reported(self) -> None:
        registration = {"email": "credits@example.com", "password": "long-password-1234"}
        with TestClient(app) as user_client:
            self.assertEqual(user_client.post("/api/v1/auth/register", json=registration).status_code, 201)
            managed = self.client.get("/api/v1/admin/users")
            self.assertEqual(managed.status_code, 200, managed.text)
            target = next(item for item in managed.json() if item["email"] == registration["email"])
            self.assertEqual(target["creditBalance"], 0)
            self.assertEqual(self.client.post(f"/api/v1/auth/pending/{target['id']}/approve").status_code, 200)

            recharge = self.client.post("/api/v1/admin/credits/recharge", json={
                "amount": 25, "payment_reference": "PAYMENT-UNIT-0001",
            })
            self.assertEqual(recharge.status_code, 200, recharge.text)
            self.assertEqual(recharge.json()["balance"], 25)
            duplicate = self.client.post("/api/v1/admin/credits/recharge", json={
                "amount": 25, "payment_reference": "PAYMENT-UNIT-0001",
            })
            self.assertEqual(duplicate.status_code, 409, duplicate.text)

            allocation = self.client.post(f"/api/v1/admin/users/{target['id']}/allocate", json={"amount": 12})
            self.assertEqual(allocation.status_code, 200, allocation.text)
            self.assertEqual(allocation.json()["poolBalance"], 13)
            self.assertEqual(allocation.json()["userBalance"], 12)

            login = user_client.post("/api/v1/auth/login", json=registration)
            self.assertEqual(login.status_code, 200, login.text)
            user_client.cookies.set(COOKIE_NAME, login.cookies[COOKIE_NAME])
            # Keep wallet arithmetic independent of the default model and peak/off-peak pricing.
            llm_charge = user_client.post("/api/v1/billing/charge", json={
                "operation": "llm_chat", "reference": "unit:llm:0001", "detail": {"test": True, "model": "llm-gpt"},
            })
            self.assertEqual(llm_charge.status_code, 200, llm_charge.text)
            self.assertEqual(llm_charge.json()["credits"], 1)
            video_charge = user_client.post("/api/v1/billing/charge", json={
                "operation": "storyboard_video", "reference": "unit:video:0001",
            })
            self.assertEqual(video_charge.status_code, 200, video_charge.text)
            self.assertEqual(video_charge.json()["credits"], 10)
            insufficient = user_client.post("/api/v1/billing/charge", json={
                "operation": "storyboard_video", "reference": "unit:video:0002",
            })
            self.assertEqual(insufficient.status_code, 402, insufficient.text)
            self.assertEqual(user_client.put(
                f"/api/v1/billing/usages/{llm_charge.json()['usageId']}/status",
                json={"status": "succeeded"},
            ).status_code, 200)
            settled_video = user_client.post(
                f"/api/v1/billing/usages/{video_charge.json()['usageId']}/settle-video",
                json={"duration_seconds": 0.2},
            )
            self.assertEqual(settled_video.status_code, 200, settled_video.text)

            report = user_client.get("/api/v1/resources/report")
            self.assertEqual(report.status_code, 200, report.text)
            self.assertEqual(report.json()["currentBalance"], 1)
            self.assertEqual(report.json()["totalCalls"], 2)
            self.assertEqual(report.json()["chargedCredits"], 11)
            self.assertEqual(report.json()["operationCounts"]["llm_chat"], 1)
            self.assertEqual(report.json()["operationCounts"]["storyboard_video"], 1)

    def test_aliyun_balance_refresh_reconciles_allocatable_points(self) -> None:
        with SessionLocal() as db:
            user = User(
                email="provider-funded@example.com",
                password_hash=hash_password("test-password-1234"),
                role="user",
                status="approved",
                credit_balance=100,
                credit_balance_micros=1_000_000,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.id

        first_snapshot = SimpleNamespace(
            id="aliyun-snapshot-1",
            provider="aliyun",
            currency="CNY",
            available_micros=857_600_000,
            status="ok",
            error="",
            detail={},
            fetched_at=datetime.now(timezone.utc),
        )
        with patch("app.api.v1.admin.refresh_aliyun_balance", return_value=first_snapshot):
            refreshed = self.client.post("/api/v1/admin/provider-balances/aliyun/refresh")
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        self.assertEqual(refreshed.json()["providerBalance"]["availableCredits"], 85_760)
        self.assertEqual(refreshed.json()["funding"]["userWalletCredits"], 100)
        self.assertEqual(refreshed.json()["funding"]["availableCredits"], 85_660)

        allocated = self.client.post(f"/api/v1/admin/users/{user_id}/allocate", json={"amount": 60})
        self.assertEqual(allocated.status_code, 200, allocated.text)
        self.assertEqual(allocated.json()["poolBalance"], 85_600)

        second_snapshot = SimpleNamespace(**{
            **first_snapshot.__dict__,
            "id": "aliyun-snapshot-2",
            "available_micros": 858_600_000,
        })
        with patch("app.api.v1.admin.refresh_aliyun_balance", return_value=second_snapshot):
            refreshed_again = self.client.post("/api/v1/admin/provider-balances/aliyun/refresh")
        self.assertEqual(refreshed_again.status_code, 200, refreshed_again.text)
        self.assertEqual(refreshed_again.json()["providerBalance"]["availableCredits"], 85_860)
        self.assertEqual(refreshed_again.json()["funding"]["userWalletCredits"], 160)
        self.assertEqual(refreshed_again.json()["funding"]["availableCredits"], 85_700)
        with SessionLocal() as db:
            self.assertEqual(db.query(PlatformFundingEntry).filter_by(kind="provider_sync").count(), 2)

    def test_admin_api_calls_are_unlimited_without_spending_user_allocation_credits(self) -> None:
        balance = self.client.get("/api/v1/billing/balance")
        self.assertEqual(balance.status_code, 200)
        self.assertEqual(balance.json()["balance"], 0)
        self.assertTrue(balance.json()["unlimited"])
        for operation, reference in (("llm_chat", "admin:llm:1"), ("storyboard_video", "admin:video:1")):
            charged = self.client.post("/api/v1/billing/charge", json={"operation": operation, "reference": reference})
            self.assertEqual(charged.status_code, 200, charged.text)
            self.assertEqual(charged.json()["credits"], 0)
            self.assertEqual(charged.json()["balance"], 0)
            self.assertTrue(charged.json()["unlimited"])
            repeated = self.client.post("/api/v1/billing/charge", json={"operation": operation, "reference": reference})
            self.assertEqual(repeated.json()["usageId"], charged.json()["usageId"])
            self.assertEqual(self.client.put(
                f"/api/v1/billing/usages/{charged.json()['usageId']}/status", json={"status": "succeeded"},
            ).status_code, 200)
        with SessionLocal() as db:
            self.assertEqual(db.query(ApiUsage).count(), 2)
            self.assertEqual(db.query(CreditLedgerEntry).count(), 0)
        report = self.client.get("/api/v1/resources/report").json()
        self.assertTrue(report["unlimited"])
        self.assertEqual(report["currentBalance"], 0)
        self.assertEqual(report["totalCalls"], 2)
        self.assertEqual(report["chargedCredits"], 0)
        self.assertEqual(report["successfulCalls"], 2)
        self.assertEqual(self.client.get("/api/v1/admin/users").json()[0]["usedCredits"], 0)

        registration = {"email": "limited@example.com", "password": "long-password-1234"}
        with TestClient(app) as user_client:
            self.assertEqual(user_client.post("/api/v1/auth/register", json=registration).status_code, 201)
            user_id = next(user["id"] for user in self.client.get("/api/v1/admin/users").json()
                           if user["email"] == registration["email"])
            self.assertEqual(self.client.post(f"/api/v1/auth/pending/{user_id}/approve").status_code, 200)
            funded = self.client.post("/api/v1/admin/credits/recharge", json={
                "amount": 1, "payment_reference": "PAYMENT-ADMIN-UNLIMITED-0001",
            })
            self.assertEqual(funded.status_code, 200, funded.text)
            allocation = self.client.post(f"/api/v1/admin/users/{user_id}/allocate", json={"amount": 1})
            self.assertEqual(allocation.status_code, 200, allocation.text)
            self.assertEqual(allocation.json()["adminBalance"], 0)
            self.assertEqual(allocation.json()["userBalance"], 1)
            login = user_client.post("/api/v1/auth/login", json=registration)
            self.assertEqual(login.status_code, 200)
            user_client.cookies.set(COOKIE_NAME, login.cookies[COOKIE_NAME])
            self.assertFalse(user_client.get("/api/v1/billing/balance").json()["unlimited"])
            charged = user_client.post("/api/v1/billing/charge", json={
                "operation": "llm_chat", "reference": "limited:llm:1", "detail": {"model": "llm-gpt"},
            })
            self.assertEqual(charged.status_code, 200, charged.text)
            self.assertEqual(charged.json()["balance"], 0)

    def test_reservations_refund_and_settlement_are_idempotent(self) -> None:
        registration = {"email": "settlement@example.com", "password": "long-password-1234"}
        with TestClient(app) as user_client:
            self.assertEqual(user_client.post("/api/v1/auth/register", json=registration).status_code, 201)
            user_id = next(user["id"] for user in self.client.get("/api/v1/admin/users").json()
                           if user["email"] == registration["email"])
            self.assertEqual(self.client.post(f"/api/v1/auth/pending/{user_id}/approve").status_code, 200)
            self.assertEqual(self.client.post("/api/v1/admin/credits/recharge", json={
                "amount": 100, "payment_reference": "PAYMENT-SETTLEMENT-0001",
            }).status_code, 200)
            self.assertEqual(self.client.post(
                f"/api/v1/admin/users/{user_id}/allocate", json={"amount": 100},
            ).status_code, 200)
            login = user_client.post("/api/v1/auth/login", json=registration)
            user_client.cookies.set(COOKIE_NAME, login.cookies[COOKIE_NAME])

            refundable = user_client.post("/api/v1/billing/charge", json={
                "operation": "storyboard_video", "reference": "settlement:refund:1",
            }).json()
            self.assertEqual(user_client.get("/api/v1/billing/balance").json()["balance"], 90)
            for _ in range(2):
                self.assertEqual(user_client.put(
                    f"/api/v1/billing/usages/{refundable['usageId']}/status",
                    json={"status": "failed", "reason": "upstream rejected"},
                ).status_code, 200)
            refunded_balance = user_client.get("/api/v1/billing/balance").json()
            self.assertEqual(refunded_balance["balance"], 100)
            self.assertEqual(refunded_balance["reservedMicros"], 0)

            billable = user_client.post("/api/v1/billing/charge", json={
                "operation": "storyboard_video", "reference": "settlement:video:1",
            }).json()
            for _ in range(2):
                settled = user_client.post(
                    f"/api/v1/billing/usages/{billable['usageId']}/settle-video",
                    json={"duration_seconds": 2.2},
                )
                self.assertEqual(settled.status_code, 200, settled.text)
                self.assertEqual(settled.json()["chargedMicros"], 300_000)
            self.assertEqual(user_client.get("/api/v1/billing/balance").json()["balance"], 70)
            with SessionLocal() as db:
                usage = db.get(ApiUsage, billable["usageId"])
                self.assertEqual(usage.upstream_cost_micros, 300_000)
                self.assertEqual(usage.settled_micros, 300_000)
                self.assertEqual(db.query(CreditLedgerEntry).filter_by(usage_id=usage.id).count(), 1)

    def test_deepseek_peak_and_token_categories_use_versioned_prices(self) -> None:
        peak = datetime(2026, 9, 23, 2, 0, tzinfo=timezone.utc)  # 10:00 Beijing, Wednesday
        off_peak = datetime(2026, 9, 23, 5, 0, tzinfo=timezone.utc)  # 13:00 Beijing
        self.assertEqual(deepseek_time_band(peak), "peak")
        self.assertEqual(deepseek_time_band(off_peak), "off_peak")
        national_day = datetime(2026, 10, 1, 2, 0, tzinfo=timezone.utc)
        self.assertEqual(deepseek_time_band(national_day), "off_peak")
        quote = quote_llm_actual(
            "deepseek-v4-flash",
            cache_hit_tokens=1_000_000,
            cache_miss_tokens=1_000_000,
            output_tokens=1_000_000,
            at=peak,
        )
        self.assertEqual(quote.amount_micros, 10_040_000)
        self.assertEqual(quote.pricing_version, "deepseek-cn-2026-09-23")
        self.assertEqual(quote.time_band, "peak")

    def test_admin_can_adjust_suspend_restore_and_audit_user(self) -> None:
        registration = {"email": "managed@example.com", "password": "long-password-1234"}
        with TestClient(app) as user_client:
            self.assertEqual(user_client.post("/api/v1/auth/register", json=registration).status_code, 201)
            target = next(
                user for user in self.client.get("/api/v1/admin/users").json()
                if user["email"] == registration["email"]
            )
            user_id = target["id"]
            self.assertEqual(self.client.post(f"/api/v1/auth/pending/{user_id}/approve").status_code, 200)
            funded = self.client.post("/api/v1/admin/credits/recharge", json={
                "amount": 20, "payment_reference": "PAYMENT-ADJUSTMENT-0001",
            })
            self.assertEqual(funded.status_code, 200, funded.text)

            initial_detail = self.client.get(f"/api/v1/admin/users/{user_id}")
            self.assertEqual(initial_detail.status_code, 200, initial_detail.text)
            self.assertEqual(initial_detail.json()["resources"], {
                "liveRooms": 0,
                "products": 0,
                "platformConnections": 0,
                "activeSessions": 0,
            })
            self.assertEqual(initial_detail.json()["audit"][0]["action"], "account_approved")

            login = user_client.post("/api/v1/auth/login", json=registration)
            self.assertEqual(login.status_code, 200, login.text)
            adjustments = [
                ({"mode": "add", "amount": 20, "reason": "首次配置额度"}, 20),
                ({"mode": "subtract", "amount": 3, "reason": "修正分配数量"}, 17),
                ({"mode": "set", "amount": 8, "reason": "设定最终额度"}, 8),
            ]
            for payload, expected_balance in adjustments:
                response = self.client.post(
                    f"/api/v1/admin/users/{user_id}/credits/adjust", json=payload,
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["creditBalance"], expected_balance)
            excessive = self.client.post(
                f"/api/v1/admin/users/{user_id}/credits/adjust",
                json={"mode": "subtract", "amount": 9, "reason": "不能低于零"},
            )
            self.assertEqual(excessive.status_code, 409, excessive.text)

            suspended = self.client.put(
                f"/api/v1/admin/users/{user_id}/status",
                json={"status": "suspended", "reason": "测试停用账户"},
            )
            self.assertEqual(suspended.status_code, 200, suspended.text)
            self.assertEqual(suspended.json()["status"], "suspended")
            self.assertEqual(suspended.json()["sessionsRevoked"], 1)
            self.assertEqual(user_client.get("/api/v1/auth/me").status_code, 401)
            self.assertEqual(user_client.post("/api/v1/auth/login", json=registration).status_code, 403)

            detail = self.client.get(f"/api/v1/admin/users/{user_id}").json()
            self.assertEqual(detail["user"]["status"], "suspended")
            self.assertEqual(detail["user"]["creditBalance"], 8)
            self.assertEqual(detail["resources"]["activeSessions"], 0)
            self.assertEqual(len([entry for entry in detail["ledger"] if entry["kind"] == "admin_adjustment"]), 3)
            actions = [entry["action"] for entry in detail["audit"]]
            self.assertIn("account_suspended", actions)
            self.assertEqual(actions.count("credit_adjusted"), 3)

            restored = self.client.put(
                f"/api/v1/admin/users/{user_id}/status",
                json={"status": "approved", "reason": "测试恢复账户"},
            )
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertEqual(user_client.post("/api/v1/auth/login", json=registration).status_code, 200)

        admin_id = self.client.get("/api/v1/auth/me").json()["id"]
        protected = self.client.put(
            f"/api/v1/admin/users/{admin_id}/status",
            json={"status": "suspended", "reason": "禁止停用管理员"},
        )
        self.assertEqual(protected.status_code, 422, protected.text)
        with SessionLocal() as db:
            self.assertGreaterEqual(db.query(UserAdminAudit).filter_by(target_user_id=user_id).count(), 6)

    def test_existing_password_can_be_rehashed_without_weakening_creation_policy(self) -> None:
        with self.assertRaises(ValueError):
            hash_password("ten-chars!")
        encoded = hash_password("ten-chars!", minimum_length=10)
        from app.security.accounts import verify_password
        self.assertTrue(verify_password("ten-chars!", encoded))

    def test_login_cookie_matches_http_and_https_entrypoints(self) -> None:
        credentials = {"identifier": "admin@example.com", "password": "test-password-1234"}
        with TestClient(app, base_url="http://testserver") as http_client:
            response = http_client.post("/api/v1/auth/login", json=credentials)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("secure", response.headers["set-cookie"].lower())
            self.assertEqual(http_client.get("/api/v1/auth/me").status_code, 200)
        with TestClient(app, base_url="https://testserver") as https_client:
            response = https_client.post("/api/v1/auth/login", json=credentials)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("secure", response.headers["set-cookie"].lower())
            self.assertEqual(https_client.get("/api/v1/auth/me").status_code, 200)

    def test_admin_configuration_is_masked_and_key_rotation_preserves_secrets(self) -> None:
        connection = self.client.post("/api/v1/platform-connections", json={
            "name": "测试", "platformLabel": "通用 RTMP",
            "serverUrl": "rtmp://example.com/live", "streamKey": "secret-rotation-value",
        })
        self.assertEqual(connection.status_code, 201, connection.text)
        connection_id = connection.json()["id"]
        room = self.client.post("/api/v1/live-rooms", json={"name": "历史任务", "config": room_config()}).json()
        with SessionLocal() as db:
            saved = db.get(PlatformConnection, connection_id)
            run = LiveRun(request_id="rotation-run", live_room_id=room["id"], room_version=1,
                          config_snapshot={}, media_source_kind="test_pattern", status="stopped")
            db.add(run)
            db.flush()
            snapshot = LiveRunTarget(
                live_run_id=run.id, platform_connection_id=connection_id, connection_version=1,
                connection_name="测试", platform_label="通用 RTMP", server_url="rtmp://example.com/live",
                stream_key_ciphertext=saved.stream_key_ciphertext, stream_key_last4="alue", status="stopped",
            )
            db.add(snapshot)
            db.commit()
            snapshot_id = snapshot.id
        replacement = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        response = self.client.put("/api/v1/admin/settings/platform_master_key", json={"value": replacement})
        self.assertEqual(response.status_code, 200, response.text)
        with SessionLocal() as db:
            stored = db.get(PlatformConnection, connection_id)
            self.assertEqual(decrypt_secret(stored.stream_key_ciphertext, connection_id), "secret-rotation-value")
            target = db.get(LiveRunTarget, snapshot_id)
            self.assertEqual(decrypt_secret(target.stream_key_ciphertext, connection_id), "secret-rotation-value")
        listing = self.client.get("/api/v1/admin/settings")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn(replacement, listing.text)
        self.assertNotIn("secret-rotation-value", listing.text)
        staged = self.client.put("/api/v1/admin/settings/database_url", json={"value": "postgresql+psycopg://newuser:newpass@db.test/newdb"})
        self.assertEqual(staged.status_code, 200, staged.text)
        self.assertEqual(staged.json()["mode"], "deployment")
        status = self.client.get("/api/v1/admin/settings")
        self.assertNotIn("newpass", status.text)
        self.assertTrue(next(item for item in status.json()["settings"] if item["key"] == "database_url")["saved"])
        self.assertFalse(any(item["key"] == "minio_secret_key" for item in status.json()["settings"]))

    def test_master_key_rotation_rejects_active_runs_without_changing_credentials(self) -> None:
        connection = self.client.post("/api/v1/platform-connections", json={
            "name": "轮换保护", "platformLabel": "通用 RTMP",
            "serverUrl": "rtmp://example.com/live", "streamKey": "unchanged-secret",
        }).json()
        room = self.client.post("/api/v1/live-rooms", json={"name": "未结束直播", "config": room_config()}).json()
        with SessionLocal() as db:
            db.add(LiveRun(request_id="rotation-active-run", live_room_id=room["id"], room_version=1,
                           config_snapshot={}, media_source_kind="test_pattern", status="live"))
            db.commit()
        replacement = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        response = self.client.put("/api/v1/admin/settings/platform_master_key", json={"value": replacement})
        self.assertEqual(response.status_code, 409, response.text)
        with SessionLocal() as db:
            saved = db.get(PlatformConnection, connection["id"])
            self.assertEqual(decrypt_secret(saved.stream_key_ciphertext, connection["id"]), "unchanged-secret")
        self.assertFalse(next(item for item in self.client.get("/api/v1/admin/settings").json()["settings"]
                              if item["key"] == "platform_master_key")["saved"])

    def test_admin_setting_address_validation(self) -> None:
        for name, value in (
            ("seo_voice_api_base_url", "file://example.com/media"),
            ("llm_base_url", "http://example.com/v1"),
            ("database_url", "sqlite:///tmp/new.sqlite3"),
        ):
            response = self.client.put(f"/api/v1/admin/settings/{name}", json={"value": value})
            self.assertEqual(response.status_code, 422, response.text)

    def test_bailian_admin_key_is_encrypted_and_rotates_immediately(self) -> None:
        with patch.object(settings, "bailian_tts_api_key", "environment-key"):
            initial = self.client.get("/api/v1/tts/bailian/configuration")
            self.assertEqual(initial.json(), {
                "configured": True, "base_url": "https://dashscope.aliyuncs.com/api/v1", "credential_id": bailian_fingerprint("environment-key"),
            })
            for key in ("saved-bailian-key-one", "saved-bailian-key-two"):
                saved = self.client.put("/api/v1/admin/settings/bailian_tts_api_key", json={"value": key})
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["mode"], "api")
                # Another process may still have the original environment value.
                settings.bailian_tts_api_key = "environment-key"
                configuration = self.client.get("/api/v1/tts/bailian/configuration")
                self.assertEqual(configuration.json()["credential_id"], bailian_fingerprint(key))
                listing = self.client.get("/api/v1/admin/settings")
                setting = next(item for item in listing.json()["settings"] if item["key"] == "bailian_tts_api_key")
                self.assertTrue(setting["saved"])
                self.assertTrue(setting["configured"])
                self.assertNotIn(key, listing.text + configuration.text + saved.text)
                with SessionLocal() as db:
                    row = db.get(SystemSetting, "bailian_tts_api_key")
                    self.assertNotIn(key, row.encrypted_value)
                    self.assertEqual(decrypt_setting(row.key, row.encrypted_value), key)

    def test_bailian_requires_login_and_only_admin_can_change_key(self) -> None:
        with patch.object(settings, "bailian_tts_api_key", "platform-bailian-key"), TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/tts/bailian/configuration").status_code, 401)
            self.assertEqual(client.post("/api/v1/tts/bailian/request", json={}).status_code, 401)
            with SessionLocal() as db:
                user = User(email="tts-viewer@example.com", password_hash=hash_password("test-password-1234"),
                            role="user", status="approved")
                db.add(user)
                db.commit()
                client.cookies.set(COOKIE_NAME, create_session(db, user))
            self.assertEqual(client.get("/api/v1/tts/bailian/configuration").status_code, 200)
            self.assertEqual(client.put("/api/v1/admin/settings/bailian_tts_api_key",
                                        json={"value": "forbidden"}).status_code, 403)
            with patch("app.api.v1.bailian_tts.synthesize_speech", new_callable=AsyncMock,
                       return_value={"audio": {"data": "UklGRg=="}}) as speech:
                result = client.post("/api/v1/tts/bailian/request", json={
                    "credential_id": bailian_fingerprint("platform-bailian-key"),
                    "model": "qwen-audio-3.1-tts-plus", "input": {"text": "你好", "voice": "test-voice"},
                })
                speech.assert_awaited_once_with("platform-bailian-key", "https://dashscope.aliyuncs.com/api/v1", "你好", "test-voice")
            self.assertEqual(result.status_code, 200, result.text)

    def test_bailian_forwards_only_validated_input_to_fixed_official_endpoints(self) -> None:
        import httpx
        async_client = httpx.AsyncClient
        requests = []

        def official(request):
            requests.append(request)
            body = json.loads(request.content)
            output = {"audio": {"url": "https://asset.aliyuncs.com/a.wav"}} if body["model"].startswith("qwen3-") else {
                "voice_id": "qwen-test-voice", "voice": "qwen-test-voice", "preview_audio": {"data": "UklGRg=="},
            }
            return httpx.Response(200, json={"output": {**output, "debug": "must-not-be-forwarded"}})

        inputs = [
            ("qwen-voice-enrollment", {"action": "create", "target_model": "qwen-audio-3.1-tts-plus",
                "preferred_name": "avtest", "audio": {"data": "data:audio/mpeg;base64,SUQz"}, "text": "样例", "language": "zh"}),
            ("qwen-voice-design", {"action": "create", "target_model": "qwen3-tts-vd-2026-01-26",
                "preferred_name": "avtest", "voice_prompt": "专业女声", "preview_text": "欢迎", "language": "zh"}),
        ]
        with patch.object(settings, "bailian_tts_api_key", "header-only-key"), patch(
            "app.api.v1.bailian_tts.httpx.AsyncClient", side_effect=lambda **kwargs: async_client(
                transport=httpx.MockTransport(official), **kwargs,
            ),
        ):
            for model, input_body in inputs:
                response = self.client.post("/api/v1/tts/bailian/request", json={
                    "credential_id": bailian_fingerprint("header-only-key"), "model": model, "input": input_body,
                    "url": "http://localhost/private", "parameters": {"injected": True},
                })
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn("debug", response.text)
                self.assertNotIn("header-only-key", response.text)
        self.assertEqual(len(requests), 2)
        for index, request in enumerate(requests):
            expected_path = "/api/v1/services/audio/tts/customization"
            self.assertEqual(str(request.url), f"https://dashscope.aliyuncs.com{expected_path}")
            self.assertEqual(request.headers["Authorization"], "Bearer header-only-key")
            self.assertNotIn("header-only-key", request.content.decode())
            body = json.loads(request.content)
            self.assertNotIn("url", body["input"])
            self.assertEqual(body.get("parameters"), {"sample_rate": 24000, "response_format": "wav"} if index == 1 else None)
            if index == 0:
                self.assertEqual(body["model"], "voice-enrollment")
                self.assertEqual(body["input"]["action"], "create_voice")
                self.assertEqual(body["input"]["target_model"], "qwen-audio-3.1-tts-plus")
                self.assertEqual(body["input"]["prefix"], "avtest")
                self.assertEqual(body["input"]["audio"], "data:audio/mpeg;base64,SUQz")

    def test_bailian_missing_rotated_or_invalid_configuration_never_calls_provider(self) -> None:
        payload = {"credential_id": bailian_fingerprint("old-key"), "model": "qwen-audio-3.1-tts-plus",
                   "input": {"text": "你好", "voice": "test-voice"}}
        with patch("app.api.v1.bailian_tts.httpx.AsyncClient") as upstream:
            with patch.object(settings, "bailian_tts_api_key", ""):
                self.assertEqual(self.client.get("/api/v1/tts/bailian/configuration").json(), {"configured": False, "base_url": "https://dashscope.aliyuncs.com/api/v1", "credential_id": ""})
                self.assertEqual(self.client.post("/api/v1/tts/bailian/request", json=payload).status_code, 503)
            with patch.object(settings, "bailian_tts_api_key", "new-key"):
                self.assertEqual(self.client.post("/api/v1/tts/bailian/request", json=payload).status_code, 409)
                payload["credential_id"] = bailian_fingerprint("new-key")
                for model, invalid_input in [
                    ("arbitrary-model", payload["input"]),
                    (payload["model"], {"text": "字" * 801, "voice": "test-voice"}),
                    ("qwen-voice-enrollment", {"action": "create", "target_model": "qwen-audio-3.1-tts-plus",
                        "preferred_name": "avtest", "audio": {"data": "https://localhost/private"}, "text": "样例", "language": "zh"}),
                ]:
                    response = self.client.post("/api/v1/tts/bailian/request", json={**payload, "model": model, "input": invalid_input})
                    self.assertEqual(response.status_code, 422, response.text)
            upstream.assert_not_called()

    def test_bailian_provider_errors_do_not_echo_secret_or_raw_response(self) -> None:
        import httpx
        async_client = httpx.AsyncClient
        with patch.object(settings, "bailian_tts_api_key", "never-echo-this-key"):
            for status, body, expected in [
                (401, {"message": "never-echo-this-key"}, 502),
                (429, {"message": "never-echo-this-key"}, 429),
                (500, {"message": "never-echo-this-key"}, 502),
                (200, {"code": "Error", "message": "never-echo-this-key"}, 502),
                (200, None, 502),
            ]:
                with patch("app.api.v1.bailian_tts.httpx.AsyncClient", side_effect=lambda **kwargs: async_client(
                    transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)), **kwargs,
                )):
                    response = self.client.post("/api/v1/tts/bailian/request", json={
                        "credential_id": bailian_fingerprint("never-echo-this-key"), "model": "qwen-voice-enrollment",
                        "input": {"action": "create", "target_model": "qwen-audio-3.1-tts-plus",
                                  "preferred_name": "avtest", "audio": {"data": "data:audio/mpeg;base64,SUQz"}, "text": "样例", "language": "zh"},
                    })
                self.assertEqual(response.status_code, expected, response.text)
                self.assertNotIn("never-echo-this-key", response.text)
                if status == 200:
                    self.assertEqual(response.headers["x-bailian-provider-accepted"], "true")

    def test_bailian_base_url_saves_immediately_routes_requests_and_invalidates_old_registrations(self) -> None:
        import httpx
        async_client = httpx.AsyncClient
        calls = []
        with patch.object(settings, "bailian_tts_api_key", "test-region-key"), patch.object(settings, "bailian_tts_base_url", "https://dashscope.aliyuncs.com/api/v1"):
            original = self.client.get("/api/v1/tts/bailian/configuration").json()
            saved = self.client.put("/api/v1/admin/settings/bailian_tts_base_url", json={"value": "https://dashscope-intl.aliyuncs.com/"})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["mode"], "api")
            active = self.client.get("/api/v1/tts/bailian/configuration").json()
            self.assertEqual(active["base_url"], "https://dashscope-intl.aliyuncs.com/api/v1")
            self.assertNotEqual(original["credential_id"], active["credential_id"])
            for invalid in ["http://dashscope.aliyuncs.com", "https://example.com/api/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://user:pass@dashscope.aliyuncs.com/api/v1", "https://dashscope.aliyuncs.com/api/v1?token=bad"]:
                self.assertEqual(self.client.put("/api/v1/admin/settings/bailian_tts_base_url", json={"value": invalid}).status_code, 422)
            listing = self.client.get("/api/v1/admin/settings").json()["settings"]
            self.assertEqual(next(item for item in listing if item["key"] == "bailian_tts_base_url")["value"], active["base_url"])
            with patch("app.api.v1.bailian_tts.synthesize_speech", new_callable=AsyncMock,
                       return_value={"audio": {"data": "UklGRg=="}}) as speech:
                payload = {"model": "qwen-audio-3.1-tts-plus", "input": {"text": "你好", "voice": "test-voice"}, "credential_id": original["credential_id"]}
                self.assertEqual(self.client.post("/api/v1/tts/bailian/request", json=payload).status_code, 409)
                speech.assert_not_awaited()
                payload["credential_id"] = active["credential_id"]
                self.assertEqual(self.client.post("/api/v1/tts/bailian/request", json=payload).status_code, 200)
                speech.assert_awaited_once_with("test-region-key", "https://dashscope-intl.aliyuncs.com/api/v1", "你好", "test-voice")

    def test_admin_external_api_logs_include_real_provider_errors_but_reject_other_users(self) -> None:
        import httpx
        async_client = httpx.AsyncClient
        with patch.object(settings, "bailian_tts_api_key", "logged-private-key"), patch(
            "app.api.v1.bailian_tts.httpx.AsyncClient", side_effect=lambda **kwargs: async_client(
                transport=httpx.MockTransport(lambda request: httpx.Response(403, json={"code": "AccessDenied", "message": "permission denied for logged-private-key", "request_id": "cloud-test-request"})), **kwargs,
            ),
        ):
            response = self.client.post("/api/v1/tts/bailian/request", json={
                "credential_id": bailian_fingerprint("logged-private-key"), "model": "qwen-voice-enrollment", "input": {
                    "action": "create", "target_model": "qwen-audio-3.1-tts-plus", "preferred_name": "avtest",
                    "audio": {"data": "data:audio/mpeg;base64,SUQz"}, "text": "样例", "language": "zh"},
            })
            self.assertEqual(response.status_code, 502)
            logs = self.client.get("/api/v1/admin/external-api-logs?provider=bailian&status=error&q=AccessDenied")
            self.assertEqual(logs.status_code, 200, logs.text)
            self.assertEqual(len(logs.json()["items"]), 1)
            item = logs.json()["items"][0]
            self.assertEqual(item["httpStatus"], 403)
            self.assertEqual(item["requestId"], "cloud-test-request")
            self.assertIn("HTTPException", item["error"]["stack"])
            self.assertIn("/tts/bailian/request", item["context"]["route"])
            self.assertTrue(item["context"]["userId"])
            self.assertNotIn("logged-private-key", logs.text)
            self.assertIn("no-store", logs.headers["cache-control"])
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/admin/external-api-logs").status_code, 401)
            with SessionLocal() as db:
                user = User(email="logs-viewer@example.com", password_hash=hash_password("test-password-1234"), role="user", status="approved")
                db.add(user)
                db.commit()
                client.cookies.set(COOKIE_NAME, create_session(db, user))
            self.assertEqual(client.get("/api/v1/admin/external-api-logs").status_code, 403)

    def test_admin_llm_configuration_discovers_models_before_saving(self) -> None:
        original = (settings.llm_api_key, settings.llm_base_url, settings.llm_default_model_id)
        models = [{"id": "custom-vision", "ownedBy": "provider"}, {"id": "custom-text", "ownedBy": "provider"}]
        try:
            with patch("app.api.v1.admin.discover_litellm_models", new=AsyncMock(return_value=models)) as discover:
                response = self.client.put("/api/v1/admin/llm/configuration", json={
                    "base_url": "https://models.example.com/v1/", "api_key": "test-secret",
                })
                self.assertEqual(response.status_code, 200, response.text)
                discover.assert_awaited_once_with(api_key="test-secret", api_base="https://models.example.com/v1")
                self.assertEqual([item["id"] for item in response.json()["models"]], ["custom-vision", "custom-text"])
                self.assertNotIn("test-secret", response.text)
                self.assertEqual(response.json()["baseUrl"], "https://models.example.com/v1")
            listing = self.client.get("/api/v1/admin/settings").json()["settings"]
            self.assertNotIn("test-secret", json.dumps(listing))
            self.assertTrue(next(item for item in listing if item["key"] == "llm_api_key")["saved"])
            with patch("app.api.v1.admin.discover_litellm_models", new=AsyncMock(return_value=models)):
                selected = self.client.put("/api/v1/admin/llm/default-model", json={"model_id": "custom-vision"})
                self.assertEqual(selected.status_code, 200, selected.text)
                self.assertEqual(self.client.get("/health/ready").json()["llm_default_model_id"], "custom-vision")
                with patch("app.api.v1.llm.discover_litellm_models", new=AsyncMock(return_value=models)):
                    self.assertEqual(self.client.get("/api/v1/llm/models").json()["default_model_id"], "custom-vision")
            self.assertEqual(resolve_litellm_model("custom-vision")["model"], "openai/custom-vision")
            self.assertEqual(resolve_litellm_model("openai/custom-vision")["model"], "openai/openai/custom-vision")
            with patch("app.services.llm.chat.litellm.completion", return_value=SimpleNamespace(
                choices=[SimpleNamespace(message={"content": "模型响应"})],
            )) as completion:
                generated = complete_litellm_chat(get_litellm_default_model_id(), [{"role": "user", "content": "测试"}])
            self.assertEqual(generated["content"], "模型响应")
            self.assertEqual(completion.call_args.kwargs["model"], "openai/custom-vision")
            self.assertEqual(completion.call_args.kwargs["api_base"], "https://models.example.com/v1")
            self.assertEqual(completion.call_args.kwargs["api_key"], "test-secret")
            self.assertNotIn("temperature", completion.call_args.kwargs)
            with patch("app.api.v1.admin.discover_litellm_models", new=AsyncMock(return_value=models)):
                invalid = self.client.put("/api/v1/admin/llm/default-model", json={"model_id": "not-listed"})
            self.assertEqual(invalid.status_code, 422)
            self.assertEqual(self.client.get("/health/ready").json()["llm_default_model_id"], "custom-vision")
            self.assertEqual(self.client.put("/api/v1/admin/settings/llm_default_model_id", json={"value": "not-listed"}).status_code, 422)
            self.assertEqual(self.client.put("/api/v1/admin/settings/llm_api_key", json={"value": "bypass"}).status_code, 422)
            with patch("app.api.v1.admin.discover_litellm_models", new=AsyncMock(side_effect=LlmModelDiscoveryError("鉴权失败"))):
                rejected = self.client.put("/api/v1/admin/llm/configuration", json={
                    "base_url": "https://bad.example.com/v1", "api_key": "wrong-secret",
                })
            self.assertEqual(rejected.status_code, 502)
            self.assertNotIn("wrong-secret", rejected.text)
            self.assertEqual(settings.llm_api_key, "test-secret")
            self.assertEqual(settings.llm_base_url, "https://models.example.com/v1")
            with patch("app.api.v1.admin.discover_litellm_models", new=AsyncMock(return_value=models)) as discover:
                unchanged_key = self.client.put("/api/v1/admin/llm/configuration", json={
                    "base_url": "https://new.example.com/v1",
                })
                self.assertEqual(unchanged_key.status_code, 200)
                discover.assert_awaited_once_with(api_key="test-secret", api_base="https://new.example.com/v1")
        finally:
            settings.llm_api_key, settings.llm_base_url, settings.llm_default_model_id = original

    def test_llm_model_discovery_handles_compatible_catalogs_and_failures(self) -> None:
        import asyncio
        import httpx

        async_client = httpx.AsyncClient
        received = []

        def catalog(request):
            received.append((str(request.url), request.headers.get("authorization")))
            return httpx.Response(200, json={"data": [
                {"id": "model-b", "owned_by": "vendor"}, {"id": "model-a"}, {"id": "model-a"},
                {"id": "invalid model"},
            ]})

        with patch("app.services.llm.config.httpx.AsyncClient", side_effect=lambda **kwargs: async_client(
            transport=httpx.MockTransport(catalog), **kwargs,
        )):
            models = asyncio.run(discover_litellm_models(api_key="only-in-header", api_base="https://models.example.com/v1"))
        self.assertEqual([item["id"] for item in models], ["model-a", "model-b"])
        self.assertEqual(received, [("https://models.example.com/v1/models", "Bearer only-in-header")])

        for status, body in ((401, {"error": "invalid"}), (200, {"data": []})):
            with patch("app.services.llm.config.httpx.AsyncClient", side_effect=lambda **kwargs: async_client(
                transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)), **kwargs,
            )):
                with self.assertRaises(LlmModelDiscoveryError):
                    asyncio.run(discover_litellm_models(api_key="invalid", api_base="https://models.example.com/v1"))

    def test_admin_settings_recognize_environment_aliyun_keys_without_exposing_them(self) -> None:
        with patch.object(settings, "aliyun_access_key_id", "environment-id"), patch.object(
            settings, "aliyun_access_key_secret", "environment-secret"
        ):
            response = self.client.get("/api/v1/admin/settings")
        self.assertEqual(response.status_code, 200, response.text)
        listed = {item["key"]: item for item in response.json()["settings"]}
        for key in ("aliyun_access_key_id", "aliyun_access_key_secret"):
            self.assertTrue(listed[key]["configured"])
            self.assertFalse(listed[key]["saved"])
        self.assertNotIn("environment-id", response.text)
        self.assertNotIn("environment-secret", response.text)

    def test_generated_admin_credentials_require_private_new_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avatarlive-credentials-") as directory:
            path = Path(directory) / "admin.txt"
            write_generated_credentials(path, "admin@example.com", "test-password")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertIn("test-password", path.read_text(encoding="utf-8"))
            with self.assertRaises(FileExistsError):
                write_generated_credentials(path, "other@example.com", "overwrite")
            self.assertNotIn("overwrite", path.read_text(encoding="utf-8"))
            os.chmod(directory, 0o755)
            with self.assertRaises(ValueError):
                write_generated_credentials(Path(directory) / "other.txt", "admin@example.com", "password")
            os.chmod(directory, 0o700)

    def test_bootstrap_admin_if_missing_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="avatarlive-bootstrap-") as directory:
            credentials = Path(directory) / "admin.txt"
            with patch("sys.argv", [
                "bootstrap-admin",
                "--if-missing",
                "--email", "new-admin@avatarlive.app",
                "--credentials-file", str(credentials),
            ]):
                bootstrap_admin()
            self.assertFalse(credentials.exists())

    def test_bootstrap_admin_creates_private_credentials_once(self) -> None:
        with SessionLocal() as db:
            db.query(LoginSession).delete()
            db.query(User).delete()
            db.commit()
        with tempfile.TemporaryDirectory(prefix="avatarlive-bootstrap-") as directory:
            credentials = Path(directory) / "admin.txt"
            with patch("sys.argv", [
                "bootstrap-admin",
                "--if-missing",
                "--email", "new-admin@avatarlive.app",
                "--username", "admin",
                "--credentials-file", str(credentials),
            ]):
                bootstrap_admin()
                first_content = credentials.read_text(encoding="utf-8")
                bootstrap_admin()
            self.assertEqual(stat.S_IMODE(credentials.stat().st_mode), 0o600)
            self.assertIn("new-admin@avatarlive.app", first_content)
            self.assertEqual(credentials.read_text(encoding="utf-8"), first_content)
            with SessionLocal() as db:
                self.assertEqual(db.query(User).filter(User.role == "admin").count(), 1)

    def test_cross_origin_mutation_is_rejected(self) -> None:
        response = self.client.post(
            "/api/v1/live-rooms", json={"name": "不应创建", "config": room_config()},
            headers={"Origin": "https://foreign.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/v1/live-rooms").json(), [])

    def test_create_update_copy_publish_and_persist(self) -> None:
        create_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "测试直播间", "config": room_config()},
        )
        self.assertEqual(create_response.status_code, 201, create_response.text)
        created = create_response.json()
        self.assertEqual(created["version"], 1)
        self.assertEqual(created["config"]["avatarId"], "chinese")
        self.assertEqual(created["config"]["selectedTemplatePage"], 2)
        self.assertEqual(
            created["config"]["scripts"][0]["avatarVideo"]["taskId"],
            "avatar_task_0001",
        )
        self.assertEqual(
            created["config"]["scripts"][0]["avatarVideo"]["videoUrl"],
            "/aliyun-avatar-video-api/videos/avatar_task_0001/media",
        )

        room_id = created["id"]
        updated_config = room_config()
        updated_config["scripts"][0]["text"] = "修改后仍应持久化。"
        updated_config["assets"]["image"] = [
            {
                "id": "six-fort-tea",
                "kind": "image",
                "name": "六堡茶.png",
                "preview": "data:image/png;base64,c2l4LWZvcnQtdGVh",
            }
        ]
        updated_config["importedMaterialImages"] = [
            {
                "name": "六堡茶参考图.png",
                "dataUrl": "data:image/png;base64,c2NyaXB0LXRlYS1pbWFnZQ==",
            }
        ]
        updated_config["layers"].insert(
            0,
            {
                "id": "tea-title",
                "kind": "text",
                "value": "六堡茶直播专场",
                "sceneKey": "custom",
                "x": 50,
                "y": 15,
                "width": 70,
                "height": 10,
                "rotation": 0,
                "opacity": 86,
                "fontSize": 24,
                "color": "#ffffff",
                "strokeEnabled": True,
                "strokeColor": "#000000",
                "strokeWidth": 2.5,
                "backgroundEnabled": True,
                "backgroundColor": "#111827",
                "backgroundOpacity": 72,
                "backgroundRadius": 6,
                "componentInstanceId": "component-tea-banner-1",
                "componentSourceId": "tea-banner",
                "componentName": "茶品标题组件",
                "componentLayerId": "title",
                "componentRole": "title",
                "componentTextLimit": 80,
            },
        )
        update_payload = {
            "name": "测试直播间",
            "expectedVersion": created["version"],
            "config": updated_config,
        }
        update_response = self.client.put(f"/api/v1/live-rooms/{room_id}", json=update_payload)
        self.assertEqual(update_response.status_code, 200, update_response.text)
        self.assertEqual(update_response.json()["version"], 2)
        self.assertEqual(update_response.json()["status"], "draft")
        self.assertEqual(update_response.json()["config"]["assets"]["image"][0]["name"], "六堡茶.png")
        self.assertEqual(update_response.json()["config"]["importedMaterialImages"][0]["name"], "六堡茶参考图.png")
        self.assertEqual(update_response.json()["config"]["layers"][0]["strokeWidth"], 2.5)
        self.assertTrue(update_response.json()["config"]["layers"][0]["backgroundEnabled"])
        self.assertEqual(
            update_response.json()["config"]["layers"][0]["componentInstanceId"],
            "component-tea-banner-1",
        )

        stale_response = self.client.put(f"/api/v1/live-rooms/{room_id}", json=update_payload)
        self.assertEqual(stale_response.status_code, 409)

        with SessionLocal() as db:
            persisted = db.get(LiveRoom, room_id)
            self.assertIsNotNone(persisted)
            self.assertEqual(persisted.config["scripts"][0]["text"], "修改后仍应持久化。")
            self.assertEqual(
                persisted.config["scripts"][0]["avatarVideo"]["videoUrl"],
                "/aliyun-avatar-video-api/videos/avatar_task_0001/media",
            )
            self.assertEqual(persisted.config["selectedTemplatePage"], 2)

        copy_response = self.client.post(
            f"/api/v1/live-rooms/{room_id}/copy",
            json={"name": "测试直播间副本"},
        )
        self.assertEqual(copy_response.status_code, 201, copy_response.text)
        self.assertNotEqual(copy_response.json()["id"], room_id)

        publish_response = self.client.post(f"/api/v1/live-rooms/{room_id}/publish")
        self.assertEqual(publish_response.status_code, 200, publish_response.text)
        self.assertEqual(publish_response.json()["status"], "published")

        revised_config = room_config()
        revised_config["scripts"][0]["text"] = "已发布直播间修改后自动回到草稿。"
        revised_response = self.client.put(
            f"/api/v1/live-rooms/{room_id}",
            json={
                "name": "测试直播间",
                "expectedVersion": publish_response.json()["version"],
                "config": revised_config,
            },
        )
        self.assertEqual(revised_response.status_code, 200, revised_response.text)
        self.assertEqual(revised_response.json()["status"], "draft")

        list_response = self.client.get("/api/v1/live-rooms")
        self.assertEqual(list_response.status_code, 200, list_response.text)
        self.assertEqual(len(list_response.json()), 2)

        copied_room_id = copy_response.json()["id"]
        delete_response = self.client.delete(f"/api/v1/live-rooms/{copied_room_id}")
        self.assertEqual(delete_response.status_code, 204, delete_response.text)
        self.assertEqual(len(self.client.get("/api/v1/live-rooms").json()), 1)
        self.assertEqual(self.client.delete(f"/api/v1/live-rooms/{copied_room_id}").status_code, 404)

    def test_room_summaries_and_media_migration(self) -> None:
        image_bytes = b"\x89PNG\r\n\x1a\nroom-preview"
        data_url = "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")
        config = room_config()
        config["assets"]["image"] = [{"id": "asset-1", "kind": "image", "name": "素材", "preview": data_url}]
        created = self.client.post("/api/v1/live-rooms", json={"name": "媒体直播间", "config": config}).json()
        media_url = created["config"]["assets"]["image"][0]["preview"]
        self.assertTrue(media_url.startswith("/api/v1/live-rooms/media/"))
        self.assertEqual(self.client.get(media_url).content, image_bytes)

        summaries = self.client.get("/api/v1/live-rooms/summaries")
        self.assertEqual(summaries.status_code, 200, summaries.text)
        self.assertEqual(len(summaries.json()), 1)
        self.assertEqual(summaries.json()[0]["id"], created["id"])
        self.assertNotIn("config", summaries.json()[0])
        self.assertNotIn("data:image", summaries.text)

        with SessionLocal() as db:
            room = db.get(LiveRoom, created["id"])
            legacy_config = dict(room.config)
            legacy_config["importedMaterialImages"] = [{"name": "旧图片", "dataUrl": data_url}]
            legacy_config["layers"] = [dict(legacy_config["layers"][0], preview=data_url)]
            room.config = legacy_config
            db.commit()
        scene_response = self.client.get(f"/api/v1/live-rooms/{created['id']}/scene")
        self.assertEqual(scene_response.status_code, 200, scene_response.text)
        self.assertEqual(scene_response.json()["layers"][0]["preview"], media_url)
        self.assertNotIn("scripts", scene_response.json())
        self.assertNotIn("data:image", scene_response.text)
        loaded = self.client.get(f"/api/v1/live-rooms/{created['id']}").json()
        self.assertEqual(loaded["config"]["importedMaterialImages"][0]["dataUrl"], media_url)
        with SessionLocal() as db:
            self.assertEqual(len(db.query(LiveRoomMedia).all()), 1)
            self.assertNotIn("data:image", str(db.get(LiveRoom, created["id"]).config))

        copied = self.client.post(f"/api/v1/live-rooms/{created['id']}/copy", json={}).json()
        self.assertEqual(copied["config"]["assets"]["image"][0]["preview"], media_url)
        self.assertEqual(self.client.delete(f"/api/v1/live-rooms/{created['id']}").status_code, 204)
        self.assertEqual(self.client.get(media_url).content, image_bytes)

        with SessionLocal() as db:
            other = User(email="media-viewer@example.com", password_hash=hash_password("test-password-1234"), status="approved")
            db.add(other)
            db.commit()
            other_token = create_session(db, other)
        with TestClient(app) as other_client:
            other_client.cookies.set(COOKIE_NAME, other_token)
            self.assertEqual(other_client.get(media_url).status_code, 404)
            self.assertEqual(other_client.get("/api/v1/live-rooms/summaries").json(), [])

    def test_room_card_summary_and_playback_duration(self) -> None:
        image_bytes = b"\x89PNG\r\n\x1a\ncover-preview"
        data_url = "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")
        config = room_config()
        config["layers"].append({
            "id": "background", "kind": "image", "value": "直播间封面", "sceneKey": "templateBackground",
            "preview": data_url, "x": 50, "y": 50, "width": 100, "height": 100,
            "rotation": 0, "opacity": 100,
        })
        created = self.client.post("/api/v1/live-rooms", json={"name": "卡片测试", "config": config}).json()
        room_id = created["id"]
        summary = self.client.get("/api/v1/live-rooms/summaries").json()[0]
        self.assertEqual(summary["name"], "卡片测试")
        self.assertEqual(summary["avatarId"], "chinese")
        self.assertEqual(summary["scriptTitle"], "测试开场")
        self.assertEqual(summary["scriptPreview"], "欢迎进入测试直播间。")
        self.assertEqual(summary["scriptCount"], 1)
        self.assertEqual(summary["totalPlaybackSeconds"], 0)
        self.assertEqual(summary["coverUrl"], created["config"]["layers"][1]["preview"])
        self.assertNotIn("data:image", str(summary))
        scene = self.client.get(f"/api/v1/live-rooms/{room_id}/scene").json()
        self.assertEqual(scene["avatarId"], "chinese")
        self.assertEqual(scene["selectedTemplateId"], "food")
        self.assertEqual(scene["layers"][1]["preview"], summary["coverUrl"])
        self.assertNotIn("scripts", scene)

        started = self.client.post(f"/api/v1/live-rooms/{room_id}/playback-sessions")
        self.assertEqual(started.status_code, 201, started.text)
        session_id = started.json()["id"]
        with SessionLocal() as db:
            session = db.get(LiveRoomPlaybackSession, session_id)
            session.last_seen_at = utc_now() - timedelta(seconds=12)
            db.commit()
        self.assertEqual(self.client.post(f"/api/v1/live-rooms/playback-sessions/{session_id}/heartbeat").status_code, 200)
        with SessionLocal() as db:
            session = db.get(LiveRoomPlaybackSession, session_id)
            session.last_seen_at = utc_now() - timedelta(seconds=120)
            db.commit()
        self.assertEqual(self.client.post(f"/api/v1/live-rooms/playback-sessions/{session_id}/stop").status_code, 200)
        with SessionLocal() as db:
            session = db.get(LiveRoomPlaybackSession, session_id)
            saved_duration = session.duration_ms
            self.assertGreaterEqual(saved_duration, 41_000)
            self.assertLessEqual(saved_duration, 43_000)
        self.assertEqual(self.client.post(f"/api/v1/live-rooms/playback-sessions/{session_id}/stop").status_code, 200)
        with SessionLocal() as db:
            self.assertEqual(db.get(LiveRoomPlaybackSession, session_id).duration_ms, saved_duration)
            now = utc_now()
            db.add(LiveRun(
                request_id="room-card-run", live_room_id=room_id, status="stopped",
                room_version=created["version"], config_snapshot=created["config"],
                media_source_kind="browser_ingest", legal_source_confirmed=True,
                started_at=now - timedelta(seconds=90), stopped_at=now,
            ))
            db.commit()
        summary = self.client.get("/api/v1/live-rooms/summaries").json()[0]
        self.assertGreaterEqual(summary["totalPlaybackSeconds"], 131)
        self.assertLessEqual(summary["totalPlaybackSeconds"], 133)
        delete_response = self.client.delete(f"/api/v1/live-rooms/{room_id}")
        self.assertEqual(delete_response.status_code, 409, delete_response.text)
        self.assertEqual(delete_response.json()["detail"], "该直播间已有推流记录，暂不能删除")
        self.assertEqual(self.client.get(f"/api/v1/live-rooms/{room_id}").status_code, 200)

        with SessionLocal() as db:
            other = User(email="card-viewer@example.com", password_hash=hash_password("test-password-1234"), status="approved")
            db.add(other)
            db.commit()
            other_token = create_session(db, other)
        with TestClient(app) as other_client:
            other_client.cookies.set(COOKIE_NAME, other_token)
            self.assertEqual(other_client.get("/api/v1/live-rooms/summaries").json(), [])
            self.assertEqual(other_client.get(f"/api/v1/live-rooms/{room_id}/scene").status_code, 404)
            self.assertEqual(other_client.post(f"/api/v1/live-rooms/{room_id}/playback-sessions").status_code, 404)
            self.assertEqual(other_client.post(f"/api/v1/live-rooms/playback-sessions/{session_id}/heartbeat").status_code, 404)

    def test_live_analytics_reports_recorded_data_and_enforces_ownership(self) -> None:
        room_response = self.client.post("/api/v1/live-rooms", json={"name": "分析直播间", "config": room_config()})
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room_id = room_response.json()["id"]
        now = utc_now()
        with SessionLocal() as db:
            admin = db.scalar(select(User).where(User.role == "admin"))
            outsider = User(email="analytics-outsider@example.com", password_hash=hash_password("test-password-1234"), status="approved")
            db.add(outsider)
            db.flush()
            other_room = LiveRoom(owner_id=outsider.id, slug="analytics-other", name="其他账号直播间", config=room_config())
            db.add(other_room)
            db.flush()
            recent = LiveRun(
                request_id="analytics-recent", live_room_id=room_id, status="stopped",
                room_version=1, config_snapshot=room_config(), media_source_kind="browser_ingest",
                started_at=now - timedelta(hours=2), stopped_at=now - timedelta(hours=1),
            )
            old = LiveRun(
                request_id="analytics-old", live_room_id=room_id, status="stopped",
                room_version=1, config_snapshot=room_config(), media_source_kind="browser_ingest",
                started_at=now - timedelta(days=40, hours=2), stopped_at=now - timedelta(days=40, hours=1),
            )
            foreign = LiveRun(
                request_id="analytics-foreign", live_room_id=other_room.id, status="stopped",
                room_version=1, config_snapshot=room_config(), media_source_kind="browser_ingest",
                started_at=now - timedelta(hours=2), stopped_at=now - timedelta(hours=1),
            )
            db.add_all([recent, old, foreign])
            db.flush()
            connection = PlatformConnection(
                owner_id=admin.id, name="测试推流", platform_label="测试平台", server_url="rtmp://example.test/live",
                stream_key_ciphertext="test-ciphertext", stream_key_last4="1234",
            )
            db.add(connection)
            db.flush()
            db.add_all([
                LiveRunTarget(
                    live_run_id=recent.id, platform_connection_id=connection.id, connection_version=1,
                    connection_name=connection.name, platform_label=connection.platform_label,
                    server_url=connection.server_url, stream_key_ciphertext="test-ciphertext",
                    stream_key_last4="1234", status="stopped", started_at=now - timedelta(hours=2),
                ),
                LiveRoomPlaybackSession(live_room_id=room_id, started_at=now - timedelta(hours=1), duration_ms=120_000),
                PlatformLiveEvent(
                    platform="screen_ocr", external_event_id="analytics-comment", event_type="comment",
                    live_room_id=room_id, content="测试评论", quantity=1,
                    occurred_at=now - timedelta(minutes=10), received_at=now - timedelta(minutes=10),
                ),
                PlatformLiveEvent(
                    platform="test-bridge", external_event_id="analytics-like", event_type="like",
                    live_room_id=room_id, quantity=3,
                    occurred_at=now - timedelta(minutes=5), received_at=now - timedelta(minutes=5),
                ),
                PlatformLiveEvent(
                    platform="test-bridge", external_event_id="analytics-foreign-event", event_type="order",
                    live_room_id=other_room.id, quantity=1,
                    occurred_at=now - timedelta(minutes=5), received_at=now - timedelta(minutes=5),
                ),
            ])
            db.commit()
            outsider_cookie = create_session(db, outsider)

        path = "/api/v1/live-analytics/report"
        with TestClient(app) as anonymous:
            self.assertEqual(anonymous.get(path).status_code, 401)
        response = self.client.get(path, params={"days": 7, "roomId": room_id})
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["summary"]["startedRuns"], 1)
        self.assertEqual(report["summary"]["completedDurationSeconds"], 3600)
        self.assertEqual(report["summary"]["targetStarts"], 1)
        self.assertEqual(report["summary"]["previewSessions"], 1)
        self.assertEqual(report["summary"]["receivedEvents"], 2)
        self.assertEqual(sum(item["runs"] for item in report["trend"]), 1)
        self.assertEqual(report["platforms"], [{"label": "测试平台", "starts": 1}])
        self.assertEqual({item["type"]: item["quantity"] for item in report["eventTypes"]}, {"comment": 1, "like": 3})
        self.assertEqual(len(report["recentRuns"]), 1)
        self.assertEqual(self.client.get(path, params={"days": 365}).json()["summary"]["startedRuns"], 2)
        self.assertEqual(self.client.get(path, params={"days": 8}).status_code, 422)
        with TestClient(app) as outsider_client:
            outsider_client.cookies.set(COOKIE_NAME, outsider_cookie)
            self.assertEqual(outsider_client.get(path, params={"roomId": room_id}).status_code, 404)
            own_report = outsider_client.get(path).json()
            self.assertEqual(own_report["summary"]["startedRuns"], 1)
            self.assertEqual(own_report["summary"]["receivedEvents"], 1)

    def test_editor_draft_survives_updates_without_becoming_a_storyboard(self) -> None:
        config = room_config()
        config["editorDraft"] = "尚未加入分镜的编辑内容"
        created_response = self.client.post(
            "/api/v1/live-rooms", json={"name": "编辑稿测试", "config": config},
        )
        self.assertEqual(created_response.status_code, 201, created_response.text)
        created = created_response.json()
        self.assertEqual(created["config"]["editorDraft"], config["editorDraft"])
        self.assertEqual(len(created["config"]["scripts"]), 1)

        config["editorDraft"] = "自动保存后的新编辑稿"
        updated_response = self.client.put(
            f"/api/v1/live-rooms/{created['id']}",
            json={"name": created["name"], "expectedVersion": created["version"], "config": config},
        )
        self.assertEqual(updated_response.status_code, 200, updated_response.text)
        self.assertEqual(updated_response.json()["config"]["editorDraft"], config["editorDraft"])
        self.assertEqual(len(updated_response.json()["config"]["scripts"]), 1)
        self.assertEqual(
            self.client.get(f"/api/v1/live-rooms/{created['id']}").json()["config"]["editorDraft"],
            config["editorDraft"],
        )

        config["editorDraft"] = "a" * 20001
        rejected_response = self.client.put(
            f"/api/v1/live-rooms/{created['id']}",
            json={"name": created["name"], "expectedVersion": updated_response.json()["version"], "config": config},
        )
        self.assertEqual(rejected_response.status_code, 422)

    def test_incremental_patch_preserves_large_fields_and_validates_layer_operations(self) -> None:
        config = room_config()
        preview = f"data:image/png;base64,{'A' * 8192}"
        config["layers"][0]["preview"] = preview
        config["assets"]["image"] = [
            {"id": "large-image", "kind": "image", "name": "大图.png", "preview": preview},
        ]
        config["importedMaterialImages"] = [{"name": "参考图.png", "dataUrl": preview}]
        created_response = self.client.post(
            "/api/v1/live-rooms", json={"name": "增量保存测试", "config": config},
        )
        self.assertEqual(created_response.status_code, 201, created_response.text)
        created = created_response.json()
        room_id = created["id"]

        revised_scripts = [dict(config["scripts"][0], text="只修改这一段口播。")]
        patch_response = self.client.patch(
            f"/api/v1/live-rooms/{room_id}",
            json={
                "expectedVersion": created["version"],
                "changes": {
                    "scripts": revised_scripts,
                    "layers": {"patches": [{"id": "host", "changes": {"x": 42, "y": 61}}]},
                },
            },
        )
        self.assertEqual(patch_response.status_code, 200, patch_response.text)
        patched = patch_response.json()
        self.assertEqual(set(patched), {"id", "name", "status", "version", "updatedAt"})
        self.assertLess(len(patch_response.content), 1000)
        self.assertNotIn("config", patched)
        self.assertEqual(patched["version"], 2)

        persisted = self.client.get(f"/api/v1/live-rooms/{room_id}").json()["config"]
        self.assertEqual(persisted["scripts"][0]["text"], "只修改这一段口播。")
        self.assertEqual(persisted["layers"][0]["x"], 42)
        self.assertEqual(persisted["layers"][0]["y"], 61)
        media_url = persisted["layers"][0]["preview"]
        self.assertTrue(media_url.startswith("/api/v1/live-rooms/media/"))
        self.assertEqual(persisted["assets"]["image"][0]["preview"], media_url)
        self.assertEqual(persisted["importedMaterialImages"][0]["dataUrl"], media_url)
        self.assertEqual(self.client.get(media_url).content, base64.b64decode(preview.partition(",")[2]))

        title_layer = {
            "id": "title",
            "kind": "text",
            "value": "增量保存",
            "x": 50,
            "y": 10,
            "width": 50,
            "height": 10,
            "rotation": 0,
            "opacity": 100,
        }
        add_response = self.client.patch(
            f"/api/v1/live-rooms/{room_id}",
            json={
                "expectedVersion": patched["version"],
                "changes": {"layers": {"upsert": [title_layer], "order": ["title", "host"]}},
            },
        )
        self.assertEqual(add_response.status_code, 200, add_response.text)
        self.assertEqual(
            [layer["id"] for layer in self.client.get(f"/api/v1/live-rooms/{room_id}").json()["config"]["layers"]],
            ["title", "host"],
        )

        delete_response = self.client.patch(
            f"/api/v1/live-rooms/{room_id}",
            json={
                "expectedVersion": add_response.json()["version"],
                "changes": {"layers": {"deleteIds": ["title"], "order": ["host"]}},
            },
        )
        self.assertEqual(delete_response.status_code, 200, delete_response.text)
        current_version = delete_response.json()["version"]

        stale_response = self.client.patch(
            f"/api/v1/live-rooms/{room_id}",
            json={"expectedVersion": created["version"], "changes": {"editorDraft": "过期修改"}},
        )
        self.assertEqual(stale_response.status_code, 409, stale_response.text)

        invalid_patches = [
            {"layers": {"patches": [{"id": "host", "changes": {"unknownField": 1}}]}},
            {"layers": {"order": ["missing"]}},
            {"layers": {"upsert": [title_layer, title_layer]}},
            {"goods": []},
        ]
        for changes in invalid_patches:
            response = self.client.patch(
                f"/api/v1/live-rooms/{room_id}",
                json={"expectedVersion": current_version, "changes": changes},
            )
            self.assertEqual(response.status_code, 422, response.text)

    def test_rejects_invalid_control_console_config(self) -> None:
        invalid = room_config()
        invalid["goods"] = []
        response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "无商品直播间", "config": invalid},
        )
        self.assertEqual(response.status_code, 422)

    def test_room_library_persists_products_and_scripts(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "商品脚本测试", "config": room_config()},
        )
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room_id = room_response.json()["id"]
        product_response = self.client.post(
            f"/api/v1/live-rooms/{room_id}/products",
            json={
                "name": "精品咖啡豆",
                "sku": "COFFEE-001",
                "price": 39.9,
                "originalPrice": 59.9,
                "sellingPoints": ["新鲜烘焙", "醇厚风味"],
                "stockMessage": "库存 100 件",
                "afterSales": "七天无理由",
                "platformProductId": "douyin-001",
                "riskWords": ["全网最低"],
            },
        )
        self.assertEqual(product_response.status_code, 201, product_response.text)
        product = product_response.json()
        self.assertEqual(product["sellingPoints"], ["新鲜烘焙", "醇厚风味"])
        self.assertEqual(product["sourceType"], "self_built")
        self.assertTrue(product["selectionId"])
        script_response = self.client.post(
            f"/api/v1/live-rooms/{room_id}/scripts",
            json={
                "productId": product["id"],
                "title": "商品开场",
                "category": "开场",
                "duration": "00:20",
                "text": "欢迎来到咖啡专场。",
                "tags": ["欢迎"],
            },
        )
        self.assertEqual(script_response.status_code, 201, script_response.text)
        self.assertEqual(script_response.json()["liveRoomId"], room_id)
        self.assertEqual(script_response.json()["productId"], product["id"])
        self.assertEqual(len(self.client.get(f"/api/v1/live-rooms/{room_id}/products").json()), 1)
        self.assertEqual(len(self.client.get(f"/api/v1/live-rooms/{room_id}/scripts").json()), 1)
        catalog_response = self.client.get("/api/v1/products", params={"hasScripts": "true"})
        self.assertEqual(catalog_response.status_code, 200, catalog_response.text)
        self.assertEqual(catalog_response.json()[0]["id"], product["id"])

        second_room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "复用商品测试", "config": room_config()},
        )
        second_room_id = second_room_response.json()["id"]
        attach_response = self.client.post(
            f"/api/v1/live-rooms/{second_room_id}/product-selections",
            json={"productIds": [product["id"]]},
        )
        self.assertEqual(attach_response.status_code, 200, attach_response.text)
        self.assertEqual(attach_response.json()[0]["price"], 39.9)
        self.assertIsNone(attach_response.json()[0].get("imageUrl"))

        detach_response = self.client.delete(f"/api/v1/live-rooms/{room_id}/products/{product['id']}")
        self.assertEqual(detach_response.status_code, 204, detach_response.text)
        self.assertEqual(self.client.get(f"/api/v1/live-rooms/{room_id}/products").json(), [])
        self.assertEqual(len(self.client.get(f"/api/v1/live-rooms/{second_room_id}/products").json()), 1)
        with SessionLocal() as db:
            self.assertEqual(db.query(LiveRoomProduct).count(), 1)
            self.assertEqual(db.query(LiveRoomProductSelection).count(), 1)
            self.assertEqual(db.query(LiveRoomScriptLibrary).count(), 1)

    def test_deletes_only_unselected_self_built_catalog_products(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "商品删除测试", "config": room_config()},
        )
        room_id = room_response.json()["id"]
        product_response = self.client.post(
            "/api/v1/products",
            json={"name": "待删除旧商品", "sku": "OLD-001"},
        )
        self.assertEqual(product_response.status_code, 201, product_response.text)
        product_id = product_response.json()["id"]

        attach_response = self.client.post(
            f"/api/v1/live-rooms/{room_id}/product-selections",
            json={"productIds": [product_id]},
        )
        self.assertEqual(attach_response.status_code, 200, attach_response.text)
        selected_delete = self.client.delete(f"/api/v1/products/{product_id}")
        self.assertEqual(selected_delete.status_code, 409, selected_delete.text)

        detach_response = self.client.delete(f"/api/v1/live-rooms/{room_id}/products/{product_id}")
        self.assertEqual(detach_response.status_code, 204, detach_response.text)
        delete_response = self.client.delete(f"/api/v1/products/{product_id}")
        self.assertEqual(delete_response.status_code, 204, delete_response.text)
        catalog = self.client.get("/api/v1/products").json()
        self.assertNotIn(product_id, {product["id"] for product in catalog})

    def test_platform_event_webhook_verifies_persists_and_deduplicates(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "平台事件测试", "config": room_config()},
        )
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room_id = room_response.json()["id"]
        payload = {
            "externalEventId": "comment-0001",
            "eventType": "comment",
            "liveRoomId": room_id,
            "actorId": "viewer-7",
            "actorName": "测试观众",
            "content": "咖啡豆是什么烘焙度？",
            "occurredAt": "2026-09-01T10:00:00+00:00",
            "data": {"sourceRoomId": "platform-room-8"},
        }

        first_response = self.post_platform_event(payload)
        self.assertEqual(first_response.status_code, 202, first_response.text)
        first = first_response.json()
        self.assertTrue(first["accepted"])
        self.assertFalse(first["duplicate"])
        self.assertEqual(first["event"]["platform"], "test-bridge")
        self.assertEqual(first["event"]["content"], payload["content"])

        duplicate_response = self.post_platform_event(payload)
        self.assertEqual(duplicate_response.status_code, 202, duplicate_response.text)
        duplicate = duplicate_response.json()
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["event"]["id"], first["event"]["id"])

        list_response = self.client.get(
            f"/api/v1/live-rooms/{room_id}/platform-events",
            params={"eventType": "comment"},
        )
        self.assertEqual(list_response.status_code, 200, list_response.text)
        self.assertEqual(len(list_response.json()), 1)
        with SessionLocal() as db:
            self.assertEqual(db.query(PlatformLiveEvent).count(), 1)

    def test_masked_douyin_users_and_like_quantity_reach_room_reports(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms", json={"name": "抖音采集统计", "config": room_config()}
        )
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room_id = room_response.json()["id"]

        source = SimpleNamespace(live_room_id=room_id)
        masked = _map_event(source, {
            "id": "masked-like", "type": "like", "ts": int(time.time() * 1000),
            "user": {"id": "111111", "nickname": "观众甲"}, "data": {"count": 5},
        })
        self.assertIsNotNone(masked)
        self.assertIsNone(masked.actor_id)
        with_sec_uid = _map_event(source, {
            "id": "masked-follow", "type": "follow", "ts": int(time.time() * 1000),
            "user": {"id": "111111", "secUid": "stable-user-b", "nickname": "观众乙"},
            "data": {"action": 1},
        })
        self.assertEqual(with_sec_uid.actor_id, "stable-user-b")

        with SessionLocal() as db:
            now = datetime.now(timezone.utc)
            db.add_all([
                PlatformLiveEvent(platform="douyin", external_event_id="masked-like", event_type="like",
                                  live_room_id=room_id, actor_id="111111", actor_name="观众甲",
                                  quantity=5, data={"count": 5}, occurred_at=now),
                PlatformLiveEvent(platform="douyin", external_event_id="masked-enter", event_type="viewer_enter",
                                  live_room_id=room_id, actor_id="111111", actor_name="观众乙",
                                  quantity=1, data={}, occurred_at=now),
                PlatformLiveEvent(platform="douyin", external_event_id="masked-comment", event_type="comment",
                                  live_room_id=room_id, actor_id="111111", actor_name="观众甲",
                                  content="你好", quantity=1, data={}, occurred_at=now),
                PlatformLiveEvent(platform="douyin", external_event_id="identified-comment", event_type="comment",
                                  live_room_id=room_id, actor_id="viewer-7", actor_name="观众丙",
                                  content="请介绍一下", quantity=1, data={}, occurred_at=now),
            ])
            db.commit()

        summary = next(row for row in self.client.get("/api/v1/live-rooms/summaries").json() if row["id"] == room_id)
        self.assertEqual(summary["interactiveUserCount"], 3)
        self.assertEqual(summary["likeCount"], 5)
        overview = self.client.get("/api/v1/business-analytics/overview").json()["summary"]
        self.assertEqual(overview["interactiveUsers"], 3)
        self.assertEqual(overview["likes"], 5)
        users = self.client.get("/api/v1/business-analytics/user-report", params={"roomId": room_id}).json()["summary"]
        self.assertEqual(users["identifiedUsers"], 3)
        self.assertEqual(users["returningUsers"], 1)
        market = self.client.get("/api/v1/business-analytics/market-report", params={"roomId": room_id}).json()["summary"]
        self.assertEqual(market["uniqueUsers"], 3)
        self.assertEqual(market["likes"], 5)

    def test_platform_event_webhook_rejects_bad_signature_and_limits_bursts(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "事件安全测试", "config": room_config()},
        )
        room_id = room_response.json()["id"]
        payload = {
            "externalEventId": "follow-0001",
            "eventType": "follow",
            "liveRoomId": room_id,
        }
        invalid_response = self.post_platform_event(payload, signature="sha256=" + "0" * 64)
        self.assertEqual(invalid_response.status_code, 401, invalid_response.text)

        limiter = FixedWindowRateLimiter()
        self.assertTrue(limiter.allow("connector:127.0.0.1", 2, now=10))
        self.assertTrue(limiter.allow("connector:127.0.0.1", 2, now=11))
        self.assertFalse(limiter.allow("connector:127.0.0.1", 2, now=12))
        self.assertTrue(limiter.allow("connector:127.0.0.1", 2, now=71))

        stale_timestamp = "100"
        body = b"{}"
        with self.assertRaises(WebhookSignatureError):
            verify_webhook_signature(
                secret="test-webhook-secret-123456789",
                timestamp=stale_timestamp,
                signature=sign_webhook("test-webhook-secret-123456789", stale_timestamp, body),
                body=body,
                tolerance_seconds=300,
                now=401,
            )

    def test_platform_connection_encrypts_secret_and_tracks_reachability(self) -> None:
        stream_key = "super-private-stream-key-9876"
        create_response = self.client.post(
            "/api/v1/platform-connections",
            json={
                "name": "测试 RTMP",
                "platformLabel": "测试平台",
                "serverUrl": "rtmps://push.example.com/live/",
                "streamKey": stream_key,
            },
        )
        self.assertEqual(create_response.status_code, 201, create_response.text)
        created = create_response.json()
        self.assertEqual(created["serverUrl"], "rtmps://push.example.com/live")
        self.assertEqual(created["streamKeyLast4"], "9876")
        self.assertNotIn("streamKey", created)
        self.assertNotIn("streamKeyCiphertext", created)

        connection_id = created["id"]
        with SessionLocal() as db:
            persisted = db.get(PlatformConnection, connection_id)
            self.assertIsNotNone(persisted)
            self.assertNotIn(stream_key, persisted.stream_key_ciphertext)
            self.assertTrue(persisted.stream_key_ciphertext.startswith("v1."))

        with patch(
            "app.api.v1.platform_connections.probe_rtmp_endpoint",
            return_value="服务器可达（push.example.com:443）；推流密钥将在正式推流时校验",
        ):
            test_response = self.client.post(f"/api/v1/platform-connections/{connection_id}/test")
        self.assertEqual(test_response.status_code, 200, test_response.text)
        tested = test_response.json()
        self.assertEqual(tested["testStatus"], "passed")
        self.assertIsNotNone(tested["lastTestedAt"])

        disable_response = self.client.put(
            f"/api/v1/platform-connections/{connection_id}",
            json={
                "name": tested["name"],
                "platformLabel": tested["platformLabel"],
                "serverUrl": tested["serverUrl"],
                "status": "disabled",
                "expectedVersion": tested["version"],
            },
        )
        self.assertEqual(disable_response.status_code, 200, disable_response.text)
        self.assertEqual(disable_response.json()["status"], "disabled")

        disabled_test = self.client.post(f"/api/v1/platform-connections/{connection_id}/test")
        self.assertEqual(disabled_test.status_code, 409)

    def test_local_rtmp_self_test_reports_success_without_platform_credentials(self) -> None:
        with patch(
            "app.api.v1.platform_connections.run_local_rtmp_self_test",
            return_value=LocalRtmpSelfTestResult(message="本机 RTMP 链路正常", duration_ms=2040),
        ):
            response = self.client.post("/api/v1/platform-connections/local-rtmp-self-test")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {"passed": True, "message": "本机 RTMP 链路正常", "durationMs": 2040},
        )

    def test_local_rtmp_self_test_returns_readable_failure(self) -> None:
        with patch(
            "app.api.v1.platform_connections.run_local_rtmp_self_test",
            side_effect=LocalRtmpSelfTestError("SRS 未运行"),
        ):
            response = self.client.post("/api/v1/platform-connections/local-rtmp-self-test")

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"], "SRS 未运行")

    def test_test_pattern_uses_configured_resolution_and_frame_rate(self) -> None:
        self.assertEqual(_output_dimensions({"outputConfig": {"resolution": "1080p"}}), (1920, 1080))
        self.assertEqual(_output_dimensions({"outputConfig": {"resolution": "4K"}}), (3840, 2160))
        self.assertEqual(_output_dimensions({"outputConfig": {"resolution": "unknown"}}), (1920, 1080))

        command = _source_command(
            "rtmp://127.0.0.1/live/test",
            {"outputConfig": {"resolution": "4K", "frameRate": "60 fps"}},
        )
        self.assertIn("testsrc2=size=3840x2160:rate=60", command)

    def test_platform_connection_rejects_embedded_credentials_and_query_secrets(self) -> None:
        for server_url in (
            "https://push.example.com/live",
            "rtmp://user:password@push.example.com/live",
            "rtmp://push.example.com/live?key=secret",
        ):
            response = self.client.post(
                "/api/v1/platform-connections",
                json={
                    "name": "无效目标",
                    "platformLabel": "测试",
                    "serverUrl": server_url,
                    "streamKey": "secret",
                },
            )
            self.assertEqual(response.status_code, 422, response.text)

    def test_rtmp_probe_blocks_private_network_targets(self) -> None:
        with self.assertRaisesRegex(RtmpProbeError, "只允许测试公网"):
            probe_rtmp_endpoint("rtmp://127.0.0.1/live")

    def test_live_run_preflight_create_idempotency_and_stop(self) -> None:
        connection_response = self.client.post(
            "/api/v1/platform-connections",
            json={
                "name": "开播测试目标",
                "platformLabel": "测试平台",
                "serverUrl": "rtmps://push.example.com/live",
                "streamKey": "run-secret-1234",
            },
        )
        self.assertEqual(connection_response.status_code, 201, connection_response.text)
        connection = connection_response.json()
        with patch(
            "app.api.v1.platform_connections.probe_rtmp_endpoint",
            return_value="服务器可达（push.example.com:443）；推流密钥将在正式推流时校验",
        ):
            tested_connection_response = self.client.post(
                f"/api/v1/platform-connections/{connection['id']}/test"
            )
        self.assertEqual(tested_connection_response.status_code, 200, tested_connection_response.text)
        connection = tested_connection_response.json()

        config = room_config()
        config["selectedPlatformConnectionIds"] = [connection["id"]]
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "可开播测试间", "config": config},
        )
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room = room_response.json()
        publish_response = self.client.post(f"/api/v1/live-rooms/{room['id']}/publish")
        self.assertEqual(publish_response.status_code, 200, publish_response.text)
        room = publish_response.json()

        with patch.object(live_run_preflight.settings, "live_run_allow_test_pattern", True):
            preflight_response = self.client.post(
                "/api/v1/live-runs/preflight",
                json={
                    "liveRoomId": room["id"],
                    "expectedRoomVersion": room["version"],
                    "legalSourceConfirmed": True,
                    "mediaSource": {"kind": "test_pattern", "sourceId": "unit-test"},
                },
            )
            self.assertEqual(preflight_response.status_code, 200, preflight_response.text)
            preflight = preflight_response.json()
            self.assertTrue(preflight["ready"])
            self.assertEqual(preflight["targetCount"], 1)
            self.assertTrue(all(check["passed"] for check in preflight["checks"]))

            payload = {
                "requestId": "run-request-1234",
                "liveRoomId": room["id"],
                "expectedRoomVersion": room["version"],
                "legalSourceConfirmed": True,
                "mediaSource": {"kind": "test_pattern", "sourceId": "unit-test"},
            }
            create_response = self.client.post("/api/v1/live-runs", json=payload)
            self.assertEqual(create_response.status_code, 201, create_response.text)
            created = create_response.json()
            self.assertEqual(created["status"], "ready")
            self.assertEqual(len(created["targets"]), 1)
            self.assertEqual(created["targets"][0]["streamKeyLast4"], "1234")
            self.assertNotIn("serverUrl", created["targets"][0])
            self.assertNotIn("streamKeyCiphertext", created["targets"][0])

            retry_response = self.client.post("/api/v1/live-runs", json=payload)
            self.assertEqual(retry_response.status_code, 201, retry_response.text)
            self.assertEqual(retry_response.json()["id"], created["id"])

            with patch.object(live_run_preflight.settings, "live_run_allow_test_pattern", True), patch(
                "app.services.live_runs.supervisor.settings.media_heartbeat_interval", 0.05
            ):
                processes: list[StubMediaProcess] = []

                def spawn(command, **kwargs):
                    process = StubMediaProcess(tuple(command))
                    processes.append(process)
                    return process

                with patch.object(media_supervisor, "_spawn", side_effect=spawn):
                    start_response = self.client.post(f"/api/v1/live-runs/{created['id']}/start")
                    self.assertEqual(start_response.status_code, 200, start_response.text)
                    self.assertEqual(start_response.json()["status"], "live")
                    self.assertEqual(len(processes), 2)
                    self.assertTrue(any("testsrc2" in part for part in processes[0].command))
                    self.assertTrue(any("run-secret-1234" in part for part in processes[1].command))

        get_response = self.client.get(f"/api/v1/live-runs/{created['id']}")
        self.assertEqual(get_response.status_code, 200, get_response.text)
        stop_response = self.client.post(f"/api/v1/live-runs/{created['id']}/stop")
        self.assertEqual(stop_response.status_code, 200, stop_response.text)
        for _ in range(30):
            stop_response = self.client.get(f"/api/v1/live-runs/{created['id']}")
            if stop_response.json()["status"] == "stopped":
                break
            time.sleep(0.05)
        self.assertEqual(stop_response.json()["status"], "stopped")
        self.assertEqual(stop_response.json()["targets"][0]["status"], "stopped")

        with SessionLocal() as db:
            persisted_run = db.get(LiveRun, created["id"])
            self.assertIsNotNone(persisted_run)
            self.assertEqual(persisted_run.status, "stopped")
            persisted_target = db.query(LiveRunTarget).filter_by(live_run_id=created["id"]).one()
            self.assertEqual(persisted_target.status, "stopped")

        browser_payload = {
            "requestId": "browser-run-request-1234",
            "liveRoomId": room["id"],
            "expectedRoomVersion": room["version"],
            "legalSourceConfirmed": True,
            "mediaSource": {"kind": "browser_ingest", "sourceId": "untrusted-client-name"},
        }
        browser_create_response = self.client.post("/api/v1/live-runs", json=browser_payload)
        self.assertEqual(browser_create_response.status_code, 201, browser_create_response.text)
        browser_run = browser_create_response.json()
        self.assertEqual(browser_run["status"], "ready")
        self.assertEqual(browser_run["ingest"]["protocol"], "whip")
        self.assertEqual(browser_run["ingest"]["streamName"], browser_run["mediaSourceId"])
        self.assertNotEqual(browser_run["mediaSourceId"], "untrusted-client-name")
        self.assertIn("/rtc/v1/whip/", browser_run["ingest"]["url"])

        browser_processes: list[StubMediaProcess] = []

        def spawn_browser_target(command, **kwargs):
            process = StubMediaProcess(tuple(command))
            browser_processes.append(process)
            return process

        with patch.object(media_supervisor, "_stream_probe", return_value=True), patch.object(
            media_supervisor, "_spawn", side_effect=spawn_browser_target
        ), patch(
            "app.services.live_runs.supervisor.settings.media_heartbeat_interval", 0.05
        ):
            start_response = self.client.post(f"/api/v1/live-runs/{browser_run['id']}/start")
            self.assertEqual(start_response.status_code, 200, start_response.text)
            for _ in range(30):
                current = self.client.get(f"/api/v1/live-runs/{browser_run['id']}").json()
                if current["status"] == "live":
                    break
                time.sleep(0.05)
            self.assertEqual(current["status"], "live")
            self.assertEqual(len(browser_processes), 1)
            self.assertFalse(any("testsrc2" in part for part in browser_processes[0].command))
            self.assertTrue(any(browser_run["mediaSourceId"] in part for part in browser_processes[0].command))
            self.client.post(f"/api/v1/live-runs/{browser_run['id']}/stop")
            for _ in range(30):
                current = self.client.get(f"/api/v1/live-runs/{browser_run['id']}").json()
                if current["status"] == "stopped":
                    break
                time.sleep(0.05)
            self.assertEqual(current["status"], "stopped")

    def test_live_run_preflight_requires_published_room_and_configured_media_source(self) -> None:
        room_response = self.client.post(
            "/api/v1/live-rooms",
            json={"name": "草稿测试间", "config": room_config()},
        )
        self.assertEqual(room_response.status_code, 201, room_response.text)
        room = room_response.json()
        with patch.object(live_run_preflight.settings, "live_run_allow_test_pattern", True):
            response = self.client.post(
                "/api/v1/live-runs/preflight",
                json={
                    "liveRoomId": room["id"],
                    "expectedRoomVersion": room["version"],
                    "legalSourceConfirmed": True,
                    "mediaSource": {"kind": "test_pattern"},
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertFalse(result["ready"])
        self.assertFalse(next(check for check in result["checks"] if check["code"] == "room_published")["passed"])

        publish_response = self.client.post(f"/api/v1/live-rooms/{room['id']}/publish")
        self.assertEqual(publish_response.status_code, 200, publish_response.text)
        published = publish_response.json()
        browser_response = self.client.post(
            "/api/v1/live-runs/preflight",
            json={
                "liveRoomId": published["id"],
                "expectedRoomVersion": published["version"],
                "legalSourceConfirmed": True,
                "mediaSource": {"kind": "browser_ingest"},
            },
        )
        self.assertEqual(browser_response.status_code, 200, browser_response.text)
        self.assertFalse(browser_response.json()["ready"])
        media_check = next(
            check for check in browser_response.json()["checks"] if check["code"] == "media_source_ready"
        )
        self.assertTrue(media_check["passed"])
        self.assertIn("WHIP", media_check["message"])


if __name__ == "__main__":
    unittest.main()
