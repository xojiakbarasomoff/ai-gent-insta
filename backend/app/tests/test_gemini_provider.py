"""GeminiAIProvider + provider selection (fake client; no real API calls)."""
from __future__ import annotations

import pytest

from app.api.deps import get_ai_provider
from app.core.config import settings
from app.services.ai.provider import (
    AIMessage,
    AIRequest,
    AIResponse,
    GeminiAIProvider,
    ProviderError,
)
from app.services.ai.service import AIService
from app.services.knowledge.service import KBMatch
from app.services.safety.guard import SafetyAction


# --- fakes (mimic google-genai client.aio.models.generate_content) ----------
class _FakeResp:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeModels:
    def __init__(self, text: str) -> None:
        self._text = text
        self.last_kwargs: dict | None = None

    async def generate_content(self, **kwargs):
        self.last_kwargs = kwargs
        return _FakeResp(self._text)


class _FakeAio:
    def __init__(self, text: str) -> None:
        self.models = _FakeModels(text)


class _FakeClient:
    def __init__(self, text: str) -> None:
        self.aio = _FakeAio(text)


class _StubKnowledge:
    async def search(self, query: str, language: str, intent=None) -> list[KBMatch]:
        return [KBMatch(id=1, title="Ish vaqti", content="Klinika 09:00-18:00.", category="clinic_info")]


# --- provider selection -----------------------------------------------------
def test_gemini_missing_api_key_raises(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ai_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(RuntimeError):
        get_ai_provider()


def test_gemini_provider_built_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ai_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "g-test")
    assert isinstance(get_ai_provider(), GeminiAIProvider)


# --- provider mapping -------------------------------------------------------
@pytest.mark.asyncio
async def test_gemini_provider_maps_fake_response() -> None:
    provider = GeminiAIProvider(
        model="gemini-2.0-flash", api_key="g-test", client=_FakeClient("Klinika 9:00-18:00 ishlaydi.")
    )
    resp = await provider.generate(
        AIRequest(system="sys", messages=[], context=["Klinika 9:00-18:00 ishlaydi."], language="uz-UZ")
    )
    assert isinstance(resp, AIResponse)
    assert resp.message == "Klinika 9:00-18:00 ishlaydi."
    assert resp.raw_metadata["provider"] == "gemini"
    assert resp.raw_metadata["model"] == "gemini-2.0-flash"


@pytest.mark.asyncio
async def test_gemini_maps_roles_and_grounds_system() -> None:
    client = _FakeClient("ok")
    provider = GeminiAIProvider(model="m", api_key="g-test", client=client)
    await provider.generate(
        AIRequest(
            system="sys",
            messages=[AIMessage(role="user", content="salom"), AIMessage(role="assistant", content="ha")],
            context=["Klinika 09:00-18:00."],
            language="uz-UZ",
        )
    )
    kwargs = client.aio.models.last_kwargs
    assert [c["role"] for c in kwargs["contents"]] == ["user", "model"]  # assistant -> model
    assert "Bilim bazasi:" in kwargs["config"]["system_instruction"]  # KB grounded


@pytest.mark.asyncio
async def test_gemini_error_is_wrapped() -> None:
    class _Boom:
        class aio:
            class models:
                @staticmethod
                async def generate_content(**kwargs):
                    raise ValueError("api exploded with secret g-xxx")

    provider = GeminiAIProvider(model="m", api_key="g-test", client=_Boom())
    with pytest.raises(ProviderError) as ei:
        await provider.generate(AIRequest(system="s", messages=[], language="uz-UZ"))
    assert "g-xxx" not in str(ei.value)  # never leak the underlying detail/secret


# --- AIService integration --------------------------------------------------
@pytest.mark.asyncio
async def test_gemini_pipeline_safe_grounded_answer() -> None:
    provider = GeminiAIProvider(
        model="m", api_key="g-test", client=_FakeClient("Klinika 09:00 dan 18:00 gacha ishlaydi.")
    )
    svc = AIService(provider=provider, knowledge=_StubKnowledge())
    result = await svc.respond(history=[], user_text="Ish vaqtingiz qanday?", language="uz-UZ")
    assert result.action is SafetyAction.ALLOW
    assert "09:00" in result.reply
    assert result.sources


@pytest.mark.asyncio
async def test_gemini_unsafe_output_blocked_by_reviewer() -> None:
    provider = GeminiAIProvider(
        model="m", api_key="g-test", client=_FakeClient("Sizga antibiotik iching, kuniga 3 mahal")
    )
    svc = AIService(provider=provider, knowledge=_StubKnowledge())
    result = await svc.respond(history=[], user_text="Bosh og'riyapti nima qilay?", language="uz-UZ")
    assert result.action is SafetyAction.TRANSFER
    assert "antibiotik" not in result.reply
