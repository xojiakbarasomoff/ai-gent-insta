"""GeminiAIProvider + provider selection (fake client; no real API calls, no SDK)."""
from __future__ import annotations

import pytest

from app.api.deps import get_ai_provider
from app.core.config import settings
from app.services.ai.provider import (
    AIMessage,
    AIRequest,
    AIResponse,
    GeminiAIProvider,
    MockAIProvider,
    ProviderError,
    ProviderTimeoutError,
)
from app.services.ai.service import AIService
from app.services.knowledge.service import KBMatch
from app.services.safety.guard import SafetyAction


# --- fakes (mirror the google-genai client.aio.models.generate_content shape) --
class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text
        self.model_version = "gemini-2.0-flash-001"


class _FakeModels:
    def __init__(self, text: str, *, capture: dict | None = None) -> None:
        self._text = text
        self._capture = capture

    async def generate_content(self, **kwargs):
        if self._capture is not None:
            self._capture.update(kwargs)
        return _Resp(self._text)


class _FakeAio:
    def __init__(self, text: str, *, capture: dict | None = None) -> None:
        self.models = _FakeModels(text, capture=capture)


class _FakeClient:
    def __init__(self, text: str, *, capture: dict | None = None) -> None:
        self.aio = _FakeAio(text, capture=capture)


class _StubKnowledge:
    async def search(self, query: str, language: str, intent=None) -> list[KBMatch]:
        return [KBMatch(id=1, title="Ish vaqti", content="Klinika 09:00-18:00.", category="clinic_info")]


# --- provider selection -----------------------------------------------------
def test_missing_api_key_raises_when_gemini(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ai_provider", "gemini")
    monkeypatch.setattr(settings, "google_api_key", "")
    with pytest.raises(RuntimeError):
        get_ai_provider()


def test_gemini_provider_built_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ai_provider", "gemini")
    monkeypatch.setattr(settings, "google_api_key", "gk-test")
    assert isinstance(get_ai_provider(), GeminiAIProvider)


# --- Gemini provider mapping ------------------------------------------------
@pytest.mark.asyncio
async def test_gemini_provider_maps_fake_response() -> None:
    capture: dict = {}
    provider = GeminiAIProvider(
        model="gemini-2.0-flash",
        api_key="gk-test",
        client=_FakeClient("Klinika 9:00-18:00 ishlaydi.", capture=capture),
    )
    resp = await provider.generate(
        AIRequest(
            system="sys",
            messages=[AIMessage(role="user", content="Ish vaqti?")],
            context=["Klinika 9:00-18:00 ishlaydi."],
            language="uz-UZ",
        )
    )
    assert isinstance(resp, AIResponse)
    assert resp.message == "Klinika 9:00-18:00 ishlaydi."
    assert resp.raw_metadata["provider"] == "gemini"
    # System instruction carries the grounding/safety rules + KB context.
    assert "Bilim bazasi" in capture["config"]["system_instruction"]
    assert capture["contents"][0]["role"] == "user"


@pytest.mark.asyncio
async def test_gemini_assistant_role_mapped_to_model() -> None:
    capture: dict = {}
    provider = GeminiAIProvider(
        model="m", api_key="gk", client=_FakeClient("ok", capture=capture)
    )
    await provider.generate(
        AIRequest(
            system="s",
            messages=[
                AIMessage(role="user", content="Salom"),
                AIMessage(role="assistant", content="Assalomu alaykum"),
                AIMessage(role="user", content="Manzil?"),
            ],
            language="uz-UZ",
        )
    )
    roles = [c["role"] for c in capture["contents"]]
    assert roles == ["user", "model", "user"]


@pytest.mark.asyncio
async def test_gemini_provider_error_is_wrapped() -> None:
    class _Boom:
        class aio:
            class models:
                @staticmethod
                async def generate_content(**kwargs):
                    raise ValueError("api exploded with secret gk-xxx")

    provider = GeminiAIProvider(model="m", api_key="gk-test", client=_Boom())
    with pytest.raises(ProviderError) as ei:
        await provider.generate(AIRequest(system="s", messages=[], language="uz-UZ"))
    assert "gk-xxx" not in str(ei.value)


@pytest.mark.asyncio
async def test_gemini_timeout_maps_to_timeout_error() -> None:
    import asyncio

    class _Slow:
        class aio:
            class models:
                @staticmethod
                async def generate_content(**kwargs):
                    await asyncio.sleep(1)

    provider = GeminiAIProvider(model="m", api_key="gk", timeout=0.01, client=_Slow())
    with pytest.raises(ProviderTimeoutError):
        await provider.generate(AIRequest(system="s", messages=[], language="uz-UZ"))


# --- AIService integration --------------------------------------------------
@pytest.mark.asyncio
async def test_gemini_pipeline_safe_grounded_answer() -> None:
    provider = GeminiAIProvider(
        model="m", api_key="gk", client=_FakeClient("Klinika 09:00 dan 18:00 gacha ishlaydi.")
    )
    svc = AIService(provider=provider, knowledge=_StubKnowledge())
    result = await svc.respond(history=[], user_text="Ish vaqtingiz qanday?", language="uz-UZ")
    assert result.action is SafetyAction.ALLOW
    assert "09:00" in result.reply
    assert result.sources


@pytest.mark.asyncio
async def test_gemini_emergency_bypasses_provider() -> None:
    # The safety guard must block BEFORE the provider is ever called.
    class _ShouldNotRun:
        async def generate(self, request):  # pragma: no cover - must not be called
            raise AssertionError("provider must not run on an emergency")

    svc = AIService(provider=_ShouldNotRun(), knowledge=_StubKnowledge())
    result = await svc.respond(
        history=[], user_text="Yuragim qattiq og'riyapti, nafas ololmayapman", language="uz-UZ"
    )
    assert result.action in (SafetyAction.EMERGENCY, SafetyAction.TRANSFER)
