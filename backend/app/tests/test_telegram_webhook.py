"""Telegram bot webhook: secret-token auth, pipeline, dental scope, safety.

No real Telegram Bot API, no network. The channel provider is a deterministic
MockTelegramProvider that captures outbound replies in-memory. The bot is seeded
with the DENTAL knowledge base (stomatologiya).
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.config import settings
from app.core.db import get_session
from app.main import app
from app.services.knowledge.seed_dental import seed_dental_clinic
from app.services.telegram.provider import MockTelegramProvider

API = "/api/v1"
WEBHOOK = f"{API}/telegram/webhook"
CHAT_ID = 555123
USER_ID = 555123  # private chat: chat.id == from.id
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def _update(text: str, *, update_id: int = 1, message_id: int = 10, is_bot: bool = False) -> bytes:
    body = {
        "update_id": update_id,
        "message": {
            "message_id": message_id,
            "from": {"id": USER_ID, "is_bot": is_bot, "first_name": "Ali"},
            "chat": {"id": CHAT_ID, "type": "private"},
            "date": 1700000000,
            "text": text,
        },
    }
    return json.dumps(body).encode("utf-8")


@pytest_asyncio.fixture
async def client(db_session: AsyncSession):
    async def _override():
        yield db_session

    app.dependency_overrides[get_session] = _override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def tg_provider(monkeypatch):
    """Inject a shared mock provider (no secret) so tests can read replies."""
    prov = MockTelegramProvider(secret_token="")
    monkeypatch.setattr(settings, "telegram_secret_token", "")
    monkeypatch.setattr(deps, "get_telegram_provider", lambda: prov)
    return prov


# --- provider selection / fail-fast -----------------------------------------
def test_default_telegram_provider_is_mock() -> None:
    assert isinstance(deps.get_telegram_provider(), MockTelegramProvider)


def test_bot_api_missing_token_fails_fast(monkeypatch) -> None:
    monkeypatch.setattr(settings, "telegram_provider", "bot_api")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    with pytest.raises(RuntimeError):
        deps.get_telegram_provider()


# --- secret-token authentication --------------------------------------------
@pytest.mark.asyncio
async def test_webhook_rejects_bad_secret_token(client, monkeypatch) -> None:
    prov = MockTelegramProvider(secret_token="s3cret")
    monkeypatch.setattr(settings, "telegram_secret_token", "s3cret")
    monkeypatch.setattr(deps, "get_telegram_provider", lambda: prov)
    r = await client.post(
        WEBHOOK, content=_update("Salom"), headers={SECRET_HEADER: "WRONG"}
    )
    assert r.status_code == 403
    assert prov.sent == []  # nothing processed/sent


@pytest.mark.asyncio
async def test_webhook_accepts_valid_secret_token(client, db_session, monkeypatch) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    prov = MockTelegramProvider(secret_token="s3cret")
    monkeypatch.setattr(settings, "telegram_secret_token", "s3cret")
    monkeypatch.setattr(deps, "get_telegram_provider", lambda: prov)
    r = await client.post(
        WEBHOOK, content=_update("Klinika manzili qayerda?"), headers={SECRET_HEADER: "s3cret"}
    )
    assert r.status_code == 200
    assert r.json()["received"] == 1
    assert len(prov.sent) == 1


# --- inbound message runs the dental pipeline -------------------------------
@pytest.mark.asyncio
async def test_inbound_message_runs_pipeline_and_replies(client, db_session, tg_provider) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(WEBHOOK, content=_update("Tish olib tashlash narxi qancha?"))
    assert r.status_code == 200
    data = r.json()
    assert data["received"] == 1 and data["replied"] == 1
    assert tg_provider.sent[0]["chat_id"] == str(CHAT_ID)
    assert tg_provider.sent[0]["text"]  # a non-empty grounded reply


@pytest.mark.asyncio
async def test_conversational_schedule_answers_from_kb_not_transfer(
    client, db_session, tg_provider
) -> None:
    """Conversational hours questions ("soat necida borsam boladi") must be
    answered from the dental KB, not transferred to an operator."""
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(WEBHOOK, content=_update("soat necida borsam boladi?"))
    assert r.status_code == 200
    assert r.json()["transfers"] == 0
    assert "09:00" in tg_provider.sent[0]["text"]  # grounded working hours


@pytest.mark.asyncio
async def test_start_command_returns_dental_welcome(client, db_session, tg_provider) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(WEBHOOK, content=_update("/start"))
    assert r.status_code == 200
    assert r.json() == {"received": 1, "replied": 1, "skipped": 0, "transfers": 0}
    reply = tg_provider.sent[0]["text"].lower()
    assert "stomatolog" in reply  # dental welcome, not a transfer


@pytest.mark.asyncio
async def test_emergency_message_returns_safe_message_no_medical_advice(
    client, db_session, tg_provider
) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(
        WEBHOOK, content=_update("Yuzim qattiq shishib ketdi, nafas ololmayapman")
    )
    assert r.status_code == 200
    reply = tg_provider.sent[0]["text"]
    assert "103" in reply  # emergency guidance, not a diagnosis


@pytest.mark.asyncio
async def test_medicine_question_transfers_to_operator(client, db_session, tg_provider) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(WEBHOOK, content=_update("Tish og'rig'iga qaysi dori ichsam bo'ladi?"))
    assert r.status_code == 200
    assert r.json()["transfers"] == 1
    # The reply must not contain medicine/dosage advice.
    assert "tabletka" not in tg_provider.sent[0]["text"].lower()


@pytest.mark.asyncio
async def test_empty_ai_reply_falls_back_to_safe_text(db_session, tg_provider) -> None:
    """An empty AI reply must not be sent verbatim (Telegram rejects empty text);
    the bot substitutes a safe fallback so the user always gets an answer."""
    from app.api.deps import build_telegram_service
    from app.services.telegram.provider import TelegramInboundMessage
    from app.services.telegram.service import TelegramProcessResult

    svc = build_telegram_service(db_session, provider=tg_provider)
    start = await svc._sessions.start_call(from_number="1", to_number="1", call_sid="tg:1")
    msg = TelegramInboundMessage(chat_id="1", sender_id="1", text="x")
    result = TelegramProcessResult()
    await svc._send(msg, start.call.id, "   ", result, action="test", language="uz-UZ")
    assert result.replied == 1
    assert tg_provider.sent[-1]["text"].strip()  # non-empty fallback, not the blank input


@pytest.mark.asyncio
async def test_bot_authored_message_is_skipped(client, db_session, tg_provider) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    r = await client.post(WEBHOOK, content=_update("echo from another bot", is_bot=True))
    assert r.status_code == 200
    assert r.json() == {"received": 0, "replied": 0, "skipped": 1, "transfers": 0}
    assert tg_provider.sent == []


@pytest.mark.asyncio
async def test_thread_continuity_reuses_same_session(client, db_session, tg_provider) -> None:
    await seed_dental_clinic(db_session)
    await db_session.commit()
    await client.post(WEBHOOK, content=_update("Salom", update_id=1, message_id=1))
    await client.post(WEBHOOK, content=_update("Klinika manzili qayerda?", update_id=2, message_id=2))
    # Both messages map to one CallSession (deterministic tg:<chat_id> sid).
    from sqlalchemy import select

    from app.models.call import Call

    calls = (await db_session.execute(select(Call))).scalars().all()
    tg_calls = [c for c in calls if c.twilio_call_sid == f"tg:{CHAT_ID}"]
    assert len(tg_calls) == 1
