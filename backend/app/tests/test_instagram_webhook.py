"""Instagram DM webhook: subscription handshake, signature, pipeline, safety.

No real Meta Graph API, no network. The channel provider is a deterministic
MockInstagramProvider that captures outbound replies in-memory.
"""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.config import settings
from app.core.db import get_session
from app.main import app
from app.services.instagram.provider import MockInstagramProvider
from app.services.knowledge.seed import seed_demo_clinic

API = "/api/v1"
WEBHOOK = f"{API}/instagram/webhook"
ACCOUNT_ID = "17841400000000000"  # our IG business account
USER_ID = "9988776655"  # the user who messages us


def _dm_payload(text: str, *, mid: str = "mid-1", is_echo: bool = False) -> bytes:
    message: dict = {"mid": mid, "text": text}
    if is_echo:
        message["is_echo"] = True
    body = {
        "object": "instagram",
        "entry": [
            {
                "id": ACCOUNT_ID,
                "messaging": [
                    {
                        "sender": {"id": USER_ID},
                        "recipient": {"id": ACCOUNT_ID},
                        "timestamp": 1700000000,
                        "message": message,
                    }
                ],
            }
        ],
    }
    return json.dumps(body).encode("utf-8")


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest_asyncio.fixture
async def client(db_session: AsyncSession):
    async def _override():
        yield db_session

    app.dependency_overrides[get_session] = _override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def ig_provider(monkeypatch):
    """Inject a shared mock provider (no signature) so tests can read replies."""
    prov = MockInstagramProvider(app_secret="")
    monkeypatch.setattr(settings, "instagram_app_secret", "")
    monkeypatch.setattr(deps, "get_instagram_provider", lambda: prov)
    return prov


# --- provider selection / fail-fast -----------------------------------------
def test_default_instagram_provider_is_mock() -> None:
    assert isinstance(deps.get_instagram_provider(), MockInstagramProvider)


def test_graph_missing_secret_fails_fast(monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_provider", "graph")
    monkeypatch.setattr(settings, "instagram_app_secret", "")
    with pytest.raises(RuntimeError):
        deps.get_instagram_provider()


# --- subscription handshake (GET) -------------------------------------------
@pytest.mark.asyncio
async def test_verify_echoes_challenge_when_token_matches(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_verify_token", "v-token")
    r = await client.get(
        WEBHOOK,
        params={"hub.mode": "subscribe", "hub.verify_token": "v-token", "hub.challenge": "42"},
    )
    assert r.status_code == 200
    assert r.text == "42"


@pytest.mark.asyncio
async def test_verify_rejects_wrong_token(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "instagram_verify_token", "v-token")
    r = await client.get(
        WEBHOOK,
        params={"hub.mode": "subscribe", "hub.verify_token": "WRONG", "hub.challenge": "42"},
    )
    assert r.status_code == 403


# --- signature authentication (POST) ----------------------------------------
@pytest.mark.asyncio
async def test_webhook_rejects_bad_signature(client, monkeypatch) -> None:
    prov = MockInstagramProvider(app_secret="app-secret")
    monkeypatch.setattr(settings, "instagram_app_secret", "app-secret")
    monkeypatch.setattr(deps, "get_instagram_provider", lambda: prov)
    body = _dm_payload("Salom")
    r = await client.post(
        WEBHOOK, content=body, headers={"X-Hub-Signature-256": "sha256=deadbeef"}
    )
    assert r.status_code == 403
    assert prov.sent == []  # nothing processed/sent


@pytest.mark.asyncio
async def test_webhook_accepts_valid_signature(client, db_session, monkeypatch) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    prov = MockInstagramProvider(app_secret="app-secret")
    monkeypatch.setattr(settings, "instagram_app_secret", "app-secret")
    monkeypatch.setattr(deps, "get_instagram_provider", lambda: prov)
    body = _dm_payload("Klinika manzili qayerda?")
    r = await client.post(
        WEBHOOK, content=body, headers={"X-Hub-Signature-256": _sign("app-secret", body)}
    )
    assert r.status_code == 200
    assert r.json()["received"] == 1
    assert len(prov.sent) == 1


# --- inbound DM runs the pipeline -------------------------------------------
@pytest.mark.asyncio
async def test_inbound_dm_runs_pipeline_and_replies(client, db_session, ig_provider) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    body = _dm_payload("Klinika manzili qayerda?")
    r = await client.post(WEBHOOK, content=body)
    assert r.status_code == 200
    data = r.json()
    assert data["received"] == 1 and data["replied"] == 1
    assert ig_provider.sent[0]["recipient_id"] == USER_ID
    assert ig_provider.sent[0]["text"]  # a non-empty grounded reply


@pytest.mark.asyncio
async def test_emergency_dm_returns_safe_message_no_medical_advice(
    client, db_session, ig_provider
) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    body = _dm_payload("Yuragim qattiq og'riyapti, nafas ololmayapman")
    r = await client.post(WEBHOOK, content=body)
    assert r.status_code == 200
    reply = ig_provider.sent[0]["text"]
    assert "103" in reply  # emergency guidance, not a diagnosis


@pytest.mark.asyncio
async def test_medicine_question_transfers_to_operator(client, db_session, ig_provider) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    body = _dm_payload("Qaysi dori ichsam bo'ladi?")
    r = await client.post(WEBHOOK, content=body)
    assert r.status_code == 200
    assert r.json()["transfers"] == 1
    # The reply must not contain medicine/dosage advice.
    assert "tabletka" not in ig_provider.sent[0]["text"].lower()


@pytest.mark.asyncio
async def test_echo_message_is_skipped(client, db_session, ig_provider) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    body = _dm_payload("our own outgoing message", is_echo=True)
    r = await client.post(WEBHOOK, content=body)
    assert r.status_code == 200
    assert r.json() == {"received": 0, "replied": 0, "skipped": 1, "transfers": 0}
    assert ig_provider.sent == []


@pytest.mark.asyncio
async def test_thread_continuity_reuses_same_session(client, db_session, ig_provider) -> None:
    await seed_demo_clinic(db_session)
    await db_session.commit()
    await client.post(WEBHOOK, content=_dm_payload("Salom", mid="m1"))
    await client.post(WEBHOOK, content=_dm_payload("Klinika manzili qayerda?", mid="m2"))
    # Both messages map to one CallSession (deterministic ig:<acct>:<user> sid).
    from sqlalchemy import select
    from app.models.call import Call

    calls = (await db_session.execute(select(Call))).scalars().all()
    ig_calls = [c for c in calls if c.twilio_call_sid == f"ig:{ACCOUNT_ID}:{USER_ID}"]
    assert len(ig_calls) == 1
