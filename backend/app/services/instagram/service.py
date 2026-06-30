"""InstagramService — inbound DM -> AI/safety pipeline -> outbound reply.

Thin webhook routes delegate here. A Direct-message thread is modelled as a
CallSession (reusing the SAME safety guard + KB grounding + operator-transfer +
audit pipeline as the voice/text channels), keyed by a deterministic thread id so
repeated messages in one conversation continue the same session. The user's text
NEVER reaches the LLM without passing the SafetyGuard first (medical safety).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.core.logging import get_logger
from app.services.audit.log import AuditEvent, AuditLogService
from app.services.call.session import CallSessionService
from app.services.instagram.provider import (
    InstagramInboundMessage,
    InstagramProvider,
    InstagramSendError,
    parse_inbound,
)

log = get_logger("instagram")


@dataclass
class InstagramProcessResult:
    received: int = 0
    replied: int = 0
    skipped: int = 0
    transfers: int = 0
    replies: list[dict] = field(default_factory=list)  # safe metadata, no PII beyond ids


class InstagramService:
    def __init__(
        self,
        *,
        provider: InstagramProvider,
        call_sessions: CallSessionService,
        audit: AuditLogService,
    ) -> None:
        self._provider = provider
        self._sessions = call_sessions
        self._audit = audit

    def validate_request(self, *, headers: dict, body: bytes):
        """Authenticate an inbound webhook (X-Hub-Signature-256). Returns a
        ValidationResult; the route maps a failure to a 403."""
        return self._provider.validate_inbound_request(headers=headers, body=body)

    @staticmethod
    def _thread_sid(msg: InstagramInboundMessage) -> str:
        """Deterministic, idempotent session key per (account, user) DM thread."""
        return f"ig:{msg.recipient_id}:{msg.sender_id}"

    async def handle_webhook(self, *, headers: dict, body: bytes) -> InstagramProcessResult:
        """Validate, parse, and process every inbound text DM in the payload.

        Signature validation is the caller's responsibility (it maps to a 403);
        here we assume the request is already authenticated. Each message runs
        through the full pipeline and a safe reply is sent back to the user.
        """
        messages = parse_inbound(body)
        result = InstagramProcessResult()
        for msg in messages:
            if msg.is_echo:
                result.skipped += 1
                continue
            result.received += 1
            await self._process_message(msg, result)
        return result

    async def _process_message(
        self, msg: InstagramInboundMessage, result: InstagramProcessResult
    ) -> None:
        # 1) Map the DM thread to a CallSession (idempotent on the thread id).
        start = await self._sessions.start_call(
            from_number=msg.sender_id,
            to_number=msg.recipient_id,
            call_sid=self._thread_sid(msg),
        )
        await self._audit.record(
            AuditEvent.INSTAGRAM_MESSAGE_RECEIVED,
            call_id=start.call.id,
            data={"mid": msg.mid},  # no message text in the audit metadata
        )

        # 2) Run the message through the safety + KB + operator pipeline.
        outcome = await self._sessions.handle_message(
            call_id=start.call.id, text=msg.text
        )
        if outcome.transferred:
            result.transfers += 1

        # 3) Send the safe reply back to the user via the channel provider.
        try:
            sent = await self._provider.send_text(
                recipient_id=msg.sender_id, text=outcome.reply
            )
            result.replied += 1
            result.replies.append(sent)
            await self._audit.record(
                AuditEvent.INSTAGRAM_REPLY_SENT,
                call_id=start.call.id,
                data={
                    "action": outcome.action,
                    "transferred": outcome.transferred,
                    "language": outcome.language,
                },
            )
        except InstagramSendError:
            # A delivery failure must not crash the webhook (Meta would retry the
            # whole batch). The turn is already persisted; we log + audit safely.
            result.skipped += 1
            await self._audit.record(
                AuditEvent.INSTAGRAM_REPLY_FAILED,
                call_id=start.call.id,
                data={"action": outcome.action},
            )
            log.info("instagram_reply_failed", call_id=start.call.id)
