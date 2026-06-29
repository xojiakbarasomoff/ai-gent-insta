"""InstagramService — routes inbound DMs through the AI/safety pipeline.

Thin orchestration only (no logic in the route handler). Each inbound Instagram
DM is mapped to a persistent conversation (one Call per IG user) and routed
through CallSessionService, so the SAME safety guard, KB grounding, operator
transfer and audit trail used by calls also protect Instagram. The AI reply is
then sent back via the configured Instagram provider.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.services.audit.log import AuditEvent, AuditLogService
from app.services.call.session import CallSessionService
from app.services.instagram.provider import (
    InstagramProvider,
    InstagramSendError,
    InstagramSignatureError,
)


@dataclass
class InstagramTurn:
    sender_id: str
    reply: str
    action: str
    transferred: bool
    language: str
    delivered: bool


@dataclass
class InstagramResult:
    processed: int = 0
    turns: list[InstagramTurn] = field(default_factory=list)


class InstagramService:
    def __init__(
        self,
        provider: InstagramProvider,
        call_session: CallSessionService,
        audit: AuditLogService,
    ) -> None:
        self._provider = provider
        self._calls = call_session
        self._audit = audit

    def verify_subscription(
        self, *, mode: str | None, token: str | None, challenge: str | None
    ) -> str | None:
        """Echo the challenge on a valid GET handshake, else None (-> 403)."""
        return self._provider.verify_subscription(
            mode=mode, token=token, challenge=challenge
        )

    async def handle_inbound(self, *, headers: dict, body: bytes) -> InstagramResult:
        validation = self._provider.validate_signature(headers=headers, body=body)
        if not validation.ok:
            # Reason is safe (never the secret/signature); the route maps this to 403.
            raise InstagramSignatureError(validation.reason or "invalid_signature")

        messages = self._provider.parse_inbound(body=body)
        result = InstagramResult()
        for msg in messages:
            if msg.is_echo or not msg.text:
                continue  # our own echoed messages / non-text are not turns
            turn = await self._handle_message(
                sender_id=msg.sender_id,
                recipient_id=msg.recipient_id,
                text=msg.text,
            )
            result.turns.append(turn)
            result.processed += 1
        return result

    async def _handle_message(
        self, *, sender_id: str, recipient_id: str | None, text: str
    ) -> InstagramTurn:
        # Deterministic session id per IG user → all their DMs continue one thread.
        start = await self._calls.start_call(
            from_number=f"ig:{sender_id}",
            to_number=f"ig:{recipient_id}" if recipient_id else "ig:unknown",
            call_sid=f"ig-{sender_id}",
        )
        call_id = start.call.id
        await self._audit.record(
            AuditEvent.INSTAGRAM_MESSAGE_RECEIVED,
            call_id=call_id,
            data={"channel": "instagram", "provider": self._provider.name},
        )

        outcome = await self._calls.handle_message(call_id=call_id, text=text)

        # Delivery is best-effort: a send failure must NOT crash the webhook (Meta
        # would retry the whole batch and duplicate AI turns). We log + continue.
        delivered = True
        try:
            await self._provider.send_text(recipient_id=sender_id, text=outcome.reply)
        except InstagramSendError:
            delivered = False
        await self._audit.record(
            AuditEvent.INSTAGRAM_REPLY_SENT,
            call_id=call_id,
            data={"delivered": delivered, "action": outcome.action},
        )

        return InstagramTurn(
            sender_id=sender_id,
            reply=outcome.reply,
            action=outcome.action,
            transferred=outcome.transferred,
            language=outcome.language,
            delivered=delivered,
        )
