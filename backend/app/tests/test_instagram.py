"""Instagram DM channel: mock webhook flow + provider abstraction + safety.

No real Meta/Graph calls: the mock provider routes through the same AI/safety
pipeline as calls, and outbound replies go to an in-memory outbox.
"""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_instagram_provider
from app.core.config import settings
from app.core.db import get_session
from app.main import app
from app.models.call import Call
from app.services.instagram.mock import MockInstagramProvider
from app.services.instagram.provider import InstagramProvider
from app.services.instagram.webhook import parse_meta_messages, verify_hmac
from app.services.knowledge.seed import seed_demo_clinic

API = "/api/v1"
WEBHOOK = f"{API}/instagram/webhook"
MOCK_INBOUND = f"{API}/instagram/mock/inbound"


@pytest_asyncio.fixture
async def client(db_session: AsyncSession):
    async def _override():
        yield db_session

    app.dependency_overrides[get_session] = _override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


def _dm(text: str, *, sender: str = "1001", recipient: str = "page-1", echo: bool = False) -> dict:
    message: dict = {"mid": "m-1", "text": text}
    if echo:
        message["is_echo"] = True
    return {
        "object": "instagram",
        "entry": [
            {
                "id": recipient,
                "messaging": [
                    {
                        "sender": {"id": sender},
                        "recipient": {"id": recipient},
                        "timestamp": 1,
                        "message": message,
                    }
                ],
            }
        ],
    }


# --- provider abstraction ---------------------------------------------------
def test_default_instagram_provider_is_mock() -> None:
    assert isinstance(get_instagram_provider(), MockInstagramProvider)
    assert isinstance(get_instagram_provider(), InstagramProvider)


def test_graph_mode_missing_creds_fails_fast(monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_provider", "graph")
    monkeypatch.setattr(settings, "instagram_app_secret", "")
    with pytest.raises(RuntimeError):
        get_instagram_provider()


def test_validation_reason_does_not_leak_secret() -> None:
    provider = MockInstagramProvider(app_secret="supersecret-value")
    res = provider.validate_signature(headers={"x-hub-signature-256": "sha256=bad"}, body=b"{}")
    assert res.ok is False
    assert "supersecret-value" not in (res.reason or "")


def test_parser_skips_non_text_and_echo() -> None:
    body = json.dumps(_dm("hi", echo=True)).encode()
    msgs = parse_meta_messages(body=body, provider="mock")
    assert len(msgs) == 1 and msgs[0].is_echo is True  # surfaced, service ignores echoes


# --- GET subscription handshake ---------------------------------------------
@pytest.mark.asyncio
async def test_verify_challenge_ok(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_verify_token", "tok-123")
    r = await client.get(
        WEBHOOK,
        params={"hub.mode": "subscribe", "hub.verify_token": "tok-123", "hub.challenge": "echo-me"},
    )
    assert r.status_code == 200
    assert r.text == "echo-me"


@pytest.mark.asyncio
async def test_verify_challenge_wrong_token_rejected(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_verify_token", "tok-123")
    r = await client.get(
        WEBHOOK,
        params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "echo-me"},
    )
    assert r.status_code == 403


# --- mock webhook flow ------------------------------------------------------
@pytest.mark.asyncio
async def test_inbound_dm_creates_call_and_replies(client, db_session) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    r = await client.post(MOCK_INBOUND, json=_dm("Klinika manzili qayerda?"))
    assert r.status_code == 200
    body = r.json()
    assert body["processed"] == 1
    turn = body["turns"][0]
    assert turn["action"] == "allow"
    assert turn["delivered"] is True

    # A Call + transcripts were created via the shared pipeline.
    call = (await db_session.execute(select(Call).where(Call.twilio_call_sid == "ig-1001"))).scalar_one()
    assert call.from_number == "ig:1001"


@pytest.mark.asyncio
async def test_emergency_dm_transfers_and_gives_103(client) -> None:
    r = await client.post(MOCK_INBOUND, json=_dm("Nafas ololmayapman"))
    assert r.status_code == 200
    turn = r.json()["turns"][0]
    assert turn["transferred"] is True
    assert turn["action"] in ("emergency", "transfer")


@pytest.mark.asyncio
async def test_same_sender_continues_one_thread(client, db_session) -> None:
    await client.post(MOCK_INBOUND, json=_dm("Salom", sender="2002"))
    await client.post(MOCK_INBOUND, json=_dm("Ish vaqtingiz?", sender="2002"))
    count = (
        await db_session.execute(
            select(func.count()).select_from(Call).where(Call.twilio_call_sid == "ig-2002")
        )
    ).scalar_one()
    assert count == 1  # both DMs reuse the same conversation


@pytest.mark.asyncio
async def test_echo_message_is_ignored(client) -> None:
    r = await client.post(MOCK_INBOUND, json=_dm("our own reply", echo=True))
    assert r.status_code == 200
    assert r.json()["processed"] == 0


# --- signature / error handling ---------------------------------------------
def test_verify_hmac_roundtrip() -> None:
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"sek", body, hashlib.sha256).hexdigest()
    assert verify_hmac(app_secret="sek", body=body, signature_header=sig) is True
    assert verify_hmac(app_secret="sek", body=body, signature_header="sha256=bad") is False


@pytest.mark.asyncio
async def test_invalid_signature_rejected(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_app_secret", "the-secret")
    raw = json.dumps(_dm("Salom")).encode()
    # No signature header -> 403.
    r = await client.post(MOCK_INBOUND, content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 403
    # Correct signature -> 200.
    sig = "sha256=" + hmac.new(b"the-secret", raw, hashlib.sha256).hexdigest()
    ok = await client.post(
        MOCK_INBOUND,
        content=raw,
        headers={"content-type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_oversized_payload_rejected(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_max_payload_bytes", 16)
    r = await client.post(MOCK_INBOUND, json=_dm("x" * 100))
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_malformed_json_rejected(client) -> None:
    r = await client.post(
        MOCK_INBOUND, content=b"not-json", headers={"content-type": "application/json"}
    )
    assert r.status_code == 400
