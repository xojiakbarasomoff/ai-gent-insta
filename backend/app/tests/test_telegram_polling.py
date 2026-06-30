"""Telegram long-polling provider methods (getUpdates / deleteWebhook).

No network: an injected fake httpx-like client captures the calls. The polling
runner itself reuses the webhook pipeline (covered by test_telegram_webhook.py),
so here we only assert the transport-level behaviour.
"""
from __future__ import annotations

import pytest

from app.services.telegram.provider import BotApiTelegramProvider, TelegramError


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.calls: list[tuple] = []

    async def post(self, url, json=None, timeout=None):
        self.calls.append((url, json, timeout))
        return _FakeResp(self._payload)


@pytest.mark.asyncio
async def test_get_updates_returns_result_list_and_passes_offset() -> None:
    client = _FakeClient({"ok": True, "result": [{"update_id": 5}]})
    prov = BotApiTelegramProvider(bot_token="t0ken", client=client)
    updates = await prov.get_updates(offset=10, timeout=1)
    assert updates == [{"update_id": 5}]
    url, body, timeout = client.calls[0]
    assert url.endswith("/getUpdates")
    assert body["offset"] == 10 and body["timeout"] == 1
    assert "t0ken" not in url.split("/getUpdates")[1]  # token only in the path segment


@pytest.mark.asyncio
async def test_get_updates_raises_on_not_ok() -> None:
    prov = BotApiTelegramProvider(bot_token="t", client=_FakeClient({"ok": False}))
    with pytest.raises(TelegramError):
        await prov.get_updates()


@pytest.mark.asyncio
async def test_get_updates_tolerates_missing_result() -> None:
    prov = BotApiTelegramProvider(bot_token="t", client=_FakeClient({"ok": True}))
    assert await prov.get_updates() == []


@pytest.mark.asyncio
async def test_delete_webhook_calls_endpoint() -> None:
    client = _FakeClient({"ok": True})
    prov = BotApiTelegramProvider(bot_token="t", client=client)
    await prov.delete_webhook()
    assert client.calls[0][0].endswith("/deleteWebhook")
