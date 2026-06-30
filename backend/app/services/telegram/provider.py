"""TelegramProvider interface + shared dataclasses/errors + implementations.

A provider:
  - authenticates inbound POST webhooks (Telegram's optional secret token,
    sent as the `X-Telegram-Bot-Api-Secret-Token` header),
  - parses the raw Telegram Update into normalized TelegramInboundMessage events,
  - sends an outbound text reply to a chat.

Provider-first / mock-first, exactly like the Instagram channel:
MockTelegramProvider is deterministic and never makes a network call (sent
messages are captured in-memory for tests/dev). The real BotApiTelegramProvider
(Telegram Bot API) is opt-in behind TELEGRAM_PROVIDER=bot_api. The bot token /
secret are NEVER logged or echoed in error/reason strings.
"""
from __future__ import annotations

import hmac
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

_SECRET_TOKEN_HEADER = "x-telegram-bot-api-secret-token"


@dataclass
class ValidationResult:
    ok: bool
    reason: Optional[str] = None  # safe, non-sensitive reason string


@dataclass
class TelegramInboundMessage:
    """Normalized inbound Telegram message."""

    chat_id: str  # where we reply
    sender_id: str  # the user who messaged us (from.id)
    text: str
    message_id: Optional[int] = None  # Telegram message id (for dedup/idempotency)
    update_id: Optional[int] = None
    is_bot: bool = False  # message authored by a bot -> ignore
    raw_metadata: dict = field(default_factory=dict)


class TelegramError(Exception):
    """Base Telegram channel error."""


class TelegramParseError(TelegramError):
    """The webhook payload could not be parsed (-> 400)."""


class TelegramSendError(TelegramError):
    """Sending an outbound reply failed. The provider detail is never leaked."""


def verify_secret_token(*, expected: str, provided: str) -> bool:
    """Constant-time check of the Telegram webhook secret token.

    When no secret is configured the webhook is open (Telegram still posts only
    to the registered HTTPS URL). When a secret is configured every request must
    present a matching `X-Telegram-Bot-Api-Secret-Token` header.
    """
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(expected, provided)


def parse_update(body: bytes) -> list[TelegramInboundMessage]:
    """Parse a Telegram `Update` into normalized text messages.

    Only text messages are returned. Bot-authored messages, edited messages,
    callbacks and non-text payloads (photos, stickers) are skipped — the caller
    simply does not act on them. Malformed JSON raises TelegramParseError.

    Telegram sends ONE update per webhook POST, but we return a list to keep the
    shape identical to the Instagram channel (a uniform service contract).
    """
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise TelegramParseError("malformed JSON payload") from exc
    if not isinstance(data, dict):
        raise TelegramParseError("payload must be a JSON object")

    update_id = _int_or_none(data.get("update_id"))
    # Only fresh messages drive a reply; edits/channel posts are ignored for MVP.
    message = data.get("message")
    if not isinstance(message, dict):
        return []

    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return []  # non-text (photo/sticker/contact) ignored

    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    sender_id = sender.get("id")
    if chat_id is None or sender_id is None:
        return []

    return [
        TelegramInboundMessage(
            chat_id=str(chat_id),
            sender_id=str(sender_id),
            text=text.strip(),
            message_id=_int_or_none(message.get("message_id")),
            update_id=update_id,
            is_bot=bool(sender.get("is_bot")),
            raw_metadata={"chat_type": chat.get("type")},
        )
    ]


class TelegramProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        raise NotImplementedError

    @abstractmethod
    async def send_text(self, *, chat_id: str, text: str) -> dict:
        """Send a text reply to a chat. Returns a safe (no-secret) metadata dict."""
        raise NotImplementedError


class MockTelegramProvider(TelegramProvider):
    """Deterministic provider for tests/dev. No network calls.

    Sent replies are captured in `self.sent` so tests can assert on them. The
    secret token is only enforced when one is configured.
    """

    name = "mock"

    def __init__(self, secret_token: str = "") -> None:
        self._secret_token = secret_token
        self.sent: list[dict] = []

    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        provided = headers.get(_SECRET_TOKEN_HEADER, "")
        if verify_secret_token(expected=self._secret_token, provided=provided):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, reason="invalid_secret_token")

    async def send_text(self, *, chat_id: str, text: str) -> dict:
        record = {"provider": self.name, "chat_id": chat_id, "text": text}
        self.sent.append(record)
        return {"provider": self.name, "chat_id": chat_id, "delivered": True}


class BotApiTelegramProvider(TelegramProvider):
    """Telegram Bot API implementation (opt-in via TELEGRAM_PROVIDER=bot_api).

    The bot token is injected and NEVER logged (it lives only in the request URL
    built at call time). httpx is imported lazily so the mock path has no hard
    dependency on it. The secret token is enforced when configured.
    """

    name = "bot_api"

    def __init__(
        self,
        *,
        bot_token: str,
        secret_token: str = "",
        api_base_url: str = "https://api.telegram.org",
        timeout: float = 10.0,
        client=None,
    ) -> None:
        self._bot_token = bot_token
        self._secret_token = secret_token
        self._base_url = api_base_url.rstrip("/")
        self._timeout = timeout
        self._client = client  # injectable for tests

    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        provided = headers.get(_SECRET_TOKEN_HEADER, "")
        if verify_secret_token(expected=self._secret_token, provided=provided):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, reason="invalid_secret_token")

    def _get_client(self):
        if self._client is None:
            import httpx  # imported lazily

            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def send_text(self, *, chat_id: str, text: str) -> dict:
        client = self._get_client()
        url = f"{self._base_url}/bot{self._bot_token}/sendMessage"
        payload = {"chat_id": chat_id, "text": text}
        try:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
        except Exception as exc:  # never leak the token / payload / traceback
            raise TelegramSendError(f"send failed: {type(exc).__name__}") from exc
        return {"provider": self.name, "chat_id": chat_id, "delivered": True}

    # --- long polling (local dev, no public webhook) ------------------------
    async def get_updates(
        self, *, offset: Optional[int] = None, timeout: int = 25, limit: int = 100
    ) -> list[dict]:
        """Fetch pending updates via getUpdates (long polling). Returns the raw
        Update objects. The HTTP read waits a bit longer than the poll timeout."""
        client = self._get_client()
        url = f"{self._base_url}/bot{self._bot_token}/getUpdates"
        params: dict = {"timeout": timeout, "limit": limit}
        if offset is not None:
            params["offset"] = offset
        try:
            resp = await client.post(url, json=params, timeout=timeout + 10)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # never leak the token / traceback
            raise TelegramError(f"getUpdates failed: {type(exc).__name__}") from exc
        if not data.get("ok"):
            raise TelegramError("getUpdates returned ok=false")
        result = data.get("result")
        return result if isinstance(result, list) else []

    async def delete_webhook(self) -> None:
        """Drop any registered webhook so getUpdates can be used (they are
        mutually exclusive — a set webhook makes getUpdates fail with 409)."""
        client = self._get_client()
        url = f"{self._base_url}/bot{self._bot_token}/deleteWebhook"
        try:
            resp = await client.post(url)
            resp.raise_for_status()
        except Exception as exc:
            raise TelegramError(f"deleteWebhook failed: {type(exc).__name__}") from exc


def _int_or_none(v) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
