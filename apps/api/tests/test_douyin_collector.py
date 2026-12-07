"""Regression checks for DyHub streams that remain open after a room closes."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")

from app.services.douyin_collector import DouyinCollectorManager, _closed_state


class HangingStream(httpx.AsyncByteStream):
    def __init__(self, event: dict) -> None:
        self.event = event
        self.never = asyncio.Event()

    async def __aiter__(self):
        yield f"data: {json.dumps(self.event)}\n\n".encode()
        await self.never.wait()


class DouyinCollectorStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_event_exits_even_when_sse_stays_open(self) -> None:
        manager = DouyinCollectorManager()
        source = SimpleNamespace(id="source-1", external_room_id="612390220048")
        event = {"type": "roomStatus", "data": {"status": "closed", "message": "直播间已结束"}}

        def response(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=HangingStream(event))

        with patch("app.services.douyin_collector.settings.dyhub_base_url", "http://dyhub.test"), \
             patch.object(manager, "_store_event") as store_event:
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                result = await asyncio.wait_for(manager._consume(client, source), timeout=0.5)

        self.assertEqual(result, "ended")
        store_event.assert_called_once_with(source.id, event)

    async def test_failed_room_status_exits_when_sse_stays_open(self) -> None:
        manager = DouyinCollectorManager()
        source = SimpleNamespace(id="source-1", external_room_id="612390220048")
        event = {"type": "__connected", "room": {"status": "connecting"}}

        def response(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/events":
                return httpx.Response(200, stream=HangingStream(event))
            self.assertEqual(request.url.path, "/api/rooms/612390220048")
            return httpx.Response(200, json={"room": {
                "status": "connecting",
                "error": "wss 连接未在超时内建立",
                "progress": {"step": "error", "detail": "wss 连接未在超时内建立"},
            }})

        with patch("app.services.douyin_collector.settings.dyhub_base_url", "http://dyhub.test"), \
             patch.object(manager, "_update_source", return_value=True) as update_source:
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                result = await asyncio.wait_for(manager._consume_with_status(client, source), timeout=0.5)

        self.assertEqual(result, "error")
        update_source.assert_called_once_with(
            source.id, status="error", last_error="wss 连接未在超时内建立"
        )

    def test_closed_reason_distinguishes_ended_from_disconnected(self) -> None:
        self.assertEqual(_closed_state("直播间已结束"), "ended")
        self.assertEqual(_closed_state("直播间未开播"), "waiting")
        self.assertEqual(_closed_state("wss 连接已关闭"), "reconnecting")


if __name__ == "__main__":
    unittest.main()
