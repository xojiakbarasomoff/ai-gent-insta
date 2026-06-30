"""TelegramService — inbound message -> AI/safety pipeline -> outbound reply.

Thin webhook routes delegate here. A Telegram chat is modelled as a CallSession
(reusing the SAME safety guard + KB grounding + operator-transfer + audit pipeline
as the voice/text/Instagram channels), keyed by a deterministic thread id so
repeated messages in one chat continue the same session. The user's text NEVER
reaches the LLM without passing the SafetyGuard first (medical safety).

Scope: for now the bot is DENTAL-only (TZ: "hozircha faqat stomatologiya bo'yicha
savol-javob"). It runs with a dental-scoped system prompt; off-topic questions are
politely redirected by the model and non-dental clinic facts are not in the KB, so
the anti-hallucination guard transfers them to a human instead of inventing answers.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.core.logging import get_logger
from app.services.ai.prompts import dental_system_prompt_for
from app.services.audit.log import AuditEvent, AuditLogService
from app.services.call.session import CallSessionService
from app.services.language import LanguageDetectionService
from app.services.telegram.provider import (
    TelegramInboundMessage,
    TelegramProvider,
    TelegramSendError,
    parse_update,
)

log = get_logger("telegram")

# /start and /help are standard Telegram bot commands. We answer them with a
# static, safe dental welcome (no LLM call) instead of routing them as a question.
_COMMANDS = {"/start", "/help"}
_WELCOME_UZ = (
    "Assalomu alaykum! Men stomatologiya klinikasining yordamchisiman. "
    "Tish xizmatlari, narxlar, ish vaqti, shifokorlar va qabulga yozilish "
    "bo'yicha savol bering."
)
_WELCOME_RU = (
    "Здравствуйте! Я ассистент стоматологической клиники. Спрашивайте об "
    "услугах, ценах, часах работы, врачах и записи на приём."
)
# Safe fallback when the AI yields an empty reply (Telegram rejects empty text).
_EMPTY_FALLBACK_UZ = (
    "Kechirasiz, hozir javob bera olmadim. Iltimos, savolingizni qaytaring yoki operatorga murojaat qiling."
)
_EMPTY_FALLBACK_RU = (
    "Извините, сейчас не удалось ответить. Пожалуйста, повторите вопрос или обратитесь к оператору."
)


@dataclass
class TelegramProcessResult:
    received: int = 0
    replied: int = 0
    skipped: int = 0
    transfers: int = 0
    replies: list[dict] = field(default_factory=list)  # safe metadata, no PII beyond ids


class TelegramService:
    def __init__(
        self,
        *,
        provider: TelegramProvider,
        call_sessions: CallSessionService,
        audit: AuditLogService,
        language_detector: LanguageDetectionService | None = None,
    ) -> None:
        self._provider = provider
        self._sessions = call_sessions
        self._audit = audit
        self._lang = language_detector or LanguageDetectionService()

    def validate_request(self, *, headers: dict, body: bytes):
        """Authenticate an inbound webhook (secret token). Returns a
        ValidationResult; the route maps a failure to a 403."""
        return self._provider.validate_inbound_request(headers=headers, body=body)

    @staticmethod
    def _thread_sid(msg: TelegramInboundMessage) -> str:
        """Deterministic, idempotent session key per Telegram chat."""
        return f"tg:{msg.chat_id}"

    async def handle_webhook(self, *, headers: dict, body: bytes) -> TelegramProcessResult:
        """Parse and process every inbound text message in the update.

        Secret-token validation is the caller's responsibility (it maps to a 403);
        here we assume the request is already authenticated. Each message runs
        through the full pipeline and a safe reply is sent back to the chat.
        """
        messages = parse_update(body)
        result = TelegramProcessResult()
        for msg in messages:
            if msg.is_bot:
                result.skipped += 1
                continue
            result.received += 1
            await self._process_message(msg, result)
        return result

    async def _process_message(
        self, msg: TelegramInboundMessage, result: TelegramProcessResult
    ) -> None:
        # 1) Map the chat to a CallSession (idempotent on the thread id).
        start = await self._sessions.start_call(
            from_number=msg.sender_id,
            to_number=msg.chat_id,
            call_sid=self._thread_sid(msg),
        )
        await self._audit.record(
            AuditEvent.TELEGRAM_MESSAGE_RECEIVED,
            call_id=start.call.id,
            data={"message_id": msg.message_id},  # no message text in the audit metadata
        )

        # 2a) Bot commands get a static dental welcome (no LLM, no transfer).
        command = msg.text.split()[0].split("@")[0].lower()
        if command in _COMMANDS:
            ru = self._lang.detect(msg.text).language.locale.startswith("ru")
            welcome = _WELCOME_RU if ru else _WELCOME_UZ
            await self._send(msg, start.call.id, welcome, result, action="welcome")
            return

        # 2b) Run the message through the safety + KB + operator pipeline. The
        #     dental persona prompt is resolved against the EFFECTIVE language that
        #     handle_message picks (so prompt language always matches the reply).
        outcome = await self._sessions.handle_message(
            call_id=start.call.id,
            text=msg.text,
            system_prompt_for=dental_system_prompt_for,
        )
        if outcome.transferred:
            result.transfers += 1
        await self._send(
            msg,
            start.call.id,
            outcome.reply,
            result,
            action=outcome.action,
            transferred=outcome.transferred,
            language=outcome.language,
        )

    async def _send(
        self,
        msg: TelegramInboundMessage,
        call_id: int,
        text: str,
        result: TelegramProcessResult,
        *,
        action: str,
        transferred: bool = False,
        language: str | None = None,
    ) -> None:
        """Send a reply and audit it. A delivery failure must not crash the webhook
        (Telegram would retry the whole update); the turn is already persisted."""
        # Telegram rejects empty message text — substitute a safe fallback so the
        # user always gets an answer instead of silence.
        if not text or not text.strip():
            text = _EMPTY_FALLBACK_RU if (language or "").startswith("ru") else _EMPTY_FALLBACK_UZ
        try:
            sent = await self._provider.send_text(chat_id=msg.chat_id, text=text)
            result.replied += 1
            result.replies.append(sent)
            await self._audit.record(
                AuditEvent.TELEGRAM_REPLY_SENT,
                call_id=call_id,
                data={"action": action, "transferred": transferred, "language": language},
            )
        except TelegramSendError:
            result.skipped += 1
            await self._audit.record(
                AuditEvent.TELEGRAM_REPLY_FAILED,
                call_id=call_id,
                data={"action": action},
            )
            log.info("telegram_reply_failed", chat_id=msg.chat_id)
