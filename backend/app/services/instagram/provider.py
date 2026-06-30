"""InstagramProvider interface + shared dataclasses/errors + implementations.

A provider:
  - verifies the Meta webhook subscription handshake (GET hub.challenge),
  - authenticates inbound POST webhooks (X-Hub-Signature-256 HMAC-SHA256),
  - parses the raw webhook into normalized InstagramInboundMessage events,
  - sends an outbound text reply to a user.

Provider-first / mock-first: MockInstagramProvider is deterministic and never
makes a network call (sent messages are captured in-memory for tests/dev). The
real GraphInstagramProvider (Meta Graph API) is opt-in behind INSTAGRAM_PROVIDER
=graph. Secrets/tokens are NEVER logged or echoed in error/reason strings.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

_SIGNATURE_HEADER = "x-hub-signature-256"


@dataclass
class ValidationResult:
    ok: bool
    reason: Optional[str] = None  # safe, non-sensitive reason string


@dataclass
class InstagramInboundMessage:
    """Normalized inbound Instagram Direct message."""

    sender_id: str  # the user who messaged us
    recipient_id: str  # our Instagram business account id
    text: str
    mid: Optional[str] = None  # Meta message id (for dedup/idempotency)
    timestamp: Optional[int] = None
    is_echo: bool = False  # our own outgoing message echoed back -> ignore
    raw_metadata: dict = field(default_factory=dict)


class InstagramError(Exception):
    """Base Instagram channel error."""


class InstagramSignatureError(InstagramError):
    """Signature/secret validation failed (-> 403). No secret in the message."""


class InstagramParseError(InstagramError):
    """The webhook payload could not be parsed (-> 400)."""


class InstagramSendError(InstagramError):
    """Sending an outbound reply failed. The provider detail is never leaked."""


def verify_subscription(
    *, params: dict, expected_token: str
) -> Optional[str]:
    """Meta GET verification handshake.

    Returns the hub.challenge string to echo back when mode == "subscribe" and
    the verify token matches; otherwise None (caller responds 403).
    """
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")
    if mode == "subscribe" and expected_token and token == expected_token:
        return challenge
    return None


def verify_signature(*, app_secret: str, signature_header: str, body: bytes) -> bool:
    """Constant-time HMAC-SHA256 check of the raw body against X-Hub-Signature-256.

    The header format is "sha256=<hexdigest>". Returns False on any malformed
    header so a forged/missing signature is rejected.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    provided = signature_header.split("=", 1)[1].strip()
    expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided, expected)


def parse_inbound(body: bytes) -> list[InstagramInboundMessage]:
    """Parse a Meta Instagram messaging webhook into normalized messages.

    Only text Direct messages are returned. Echoes, read/delivery receipts and
    non-text payloads (attachments, reactions) are skipped — the caller simply
    does not act on them. Malformed JSON raises InstagramParseError.
    """
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise InstagramParseError("malformed JSON payload") from exc
    if not isinstance(data, dict):
        raise InstagramParseError("payload must be a JSON object")

    out: list[InstagramInboundMessage] = []
    for entry in data.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for event in entry.get("messaging") or []:
            if not isinstance(event, dict):
                continue
            message = event.get("message")
            if not isinstance(message, dict):
                continue  # delivery/read/postback events are ignored
            text = message.get("text")
            if not isinstance(text, str) or not text.strip():
                continue  # non-text (attachments/reactions) ignored
            sender = (event.get("sender") or {}).get("id")
            recipient = (event.get("recipient") or {}).get("id")
            if not sender or not recipient:
                continue
            out.append(
                InstagramInboundMessage(
                    sender_id=str(sender),
                    recipient_id=str(recipient),
                    text=text.strip(),
                    mid=_str_or_none(message.get("mid")),
                    timestamp=_int_or_none(event.get("timestamp")),
                    is_echo=bool(message.get("is_echo")),
                    raw_metadata={"object": data.get("object")},
                )
            )
    return out


class InstagramProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        raise NotImplementedError

    @abstractmethod
    async def send_text(self, *, recipient_id: str, text: str) -> dict:
        """Send a text reply to the user. Returns a safe (no-secret) metadata dict."""
        raise NotImplementedError


class MockInstagramProvider(InstagramProvider):
    """Deterministic provider for tests/dev. No network calls.

    Sent replies are captured in `self.sent` so tests can assert on them. The
    signature is only enforced when an app secret is configured.
    """

    name = "mock"

    def __init__(self, app_secret: str = "") -> None:
        self._app_secret = app_secret
        self.sent: list[dict] = []

    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        if not self._app_secret:
            return ValidationResult(ok=True)
        signature = headers.get(_SIGNATURE_HEADER, "")
        if verify_signature(app_secret=self._app_secret, signature_header=signature, body=body):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, reason="invalid_webhook_signature")

    async def send_text(self, *, recipient_id: str, text: str) -> dict:
        record = {"provider": self.name, "recipient_id": recipient_id, "text": text}
        self.sent.append(record)
        return {"provider": self.name, "recipient_id": recipient_id, "delivered": True}


class GraphInstagramProvider(InstagramProvider):
    """Meta Graph API implementation (opt-in via INSTAGRAM_PROVIDER=graph).

    The page access token is injected and NEVER logged. httpx is imported lazily
    so the mock path has no hard dependency on it. Always enforces the HMAC
    signature on inbound webhooks.
    """

    name = "graph"

    def __init__(
        self,
        *,
        app_secret: str,
        page_access_token: str,
        graph_base_url: str = "https://graph.instagram.com",
        api_version: str = "v21.0",
        timeout: float = 10.0,
        client=None,
    ) -> None:
        self._app_secret = app_secret
        self._token = page_access_token
        self._base_url = graph_base_url.rstrip("/")
        self._api_version = api_version
        self._timeout = timeout
        self._client = client  # injectable for tests

    def validate_inbound_request(self, *, headers: dict, body: bytes) -> ValidationResult:
        signature = headers.get(_SIGNATURE_HEADER, "")
        if not self._app_secret:
            return ValidationResult(ok=False, reason="app_secret_not_configured")
        if verify_signature(app_secret=self._app_secret, signature_header=signature, body=body):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, reason="invalid_webhook_signature")

    def _get_client(self):
        if self._client is None:
            import httpx  # imported lazily

            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def send_text(self, *, recipient_id: str, text: str) -> dict:
        client = self._get_client()
        url = f"{self._base_url}/{self._api_version}/me/messages"
        payload = {"recipient": {"id": recipient_id}, "message": {"text": text}}
        try:
            resp = await client.post(
                url, params={"access_token": self._token}, json=payload
            )
            resp.raise_for_status()
        except Exception as exc:  # never leak the token / payload / traceback
            raise InstagramSendError(f"send failed: {type(exc).__name__}") from exc
        return {"provider": self.name, "recipient_id": recipient_id, "delivered": True}


def _str_or_none(v) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _int_or_none(v) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
