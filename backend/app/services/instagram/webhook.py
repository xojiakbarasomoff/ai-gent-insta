"""Shared Meta webhook helpers: HMAC signature check + message normalization.

Used by both the mock and the real Graph provider so the parsing/auth logic lives
in one tested place. No network, no provider SDK.
"""
from __future__ import annotations

import hashlib
import hmac
import json

from app.services.instagram.provider import (
    InstagramInboundMessage,
    InstagramParseError,
)

_SIGNATURE_HEADER = "x-hub-signature-256"


def verify_hmac(*, app_secret: str, body: bytes, signature_header: str | None) -> bool:
    """Validate Meta's X-Hub-Signature-256 = "sha256=<hex>" over the raw body.

    Uses a constant-time compare. The secret/signature are never logged.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    provided = signature_header.split("=", 1)[1].strip()
    expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided, expected)


def signature_from_headers(headers: dict) -> str | None:
    return headers.get(_SIGNATURE_HEADER)


def parse_meta_messages(*, body: bytes, provider: str) -> list[InstagramInboundMessage]:
    """Normalize a Meta `instagram`/`messaging` webhook body into inbound messages.

    Only text messages are surfaced (the MVP is text-first). Echoes, reactions,
    read receipts and other non-text events are skipped, not errors.
    """
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise InstagramParseError("malformed JSON payload") from exc
    if not isinstance(data, dict):
        raise InstagramParseError("payload must be a JSON object")

    messages: list[InstagramInboundMessage] = []
    for entry in _as_list(data.get("entry")):
        if not isinstance(entry, dict):
            continue
        for event in _as_list(entry.get("messaging")):
            if not isinstance(event, dict):
                continue
            msg = event.get("message")
            if not isinstance(msg, dict):
                continue  # delivery/read/postback — not an inbound text turn
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip():
                continue  # attachments/stickers without text are out of scope (MVP)
            sender = (event.get("sender") or {}).get("id")
            recipient = (event.get("recipient") or {}).get("id")
            if not sender:
                continue
            messages.append(
                InstagramInboundMessage(
                    provider=provider,
                    sender_id=str(sender),
                    recipient_id=str(recipient) if recipient else None,
                    text=text.strip(),
                    message_id=_str_or_none(msg.get("mid")),
                    timestamp=_int_or_none(event.get("timestamp")),
                    is_echo=bool(msg.get("is_echo")),
                    raw_metadata={
                        "sender_id": str(sender),
                        "recipient_id": str(recipient) if recipient else None,
                        "mid": _str_or_none(msg.get("mid")),
                    },
                )
            )
    return messages


def _as_list(v) -> list:
    return v if isinstance(v, list) else []


def _str_or_none(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _int_or_none(v) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
