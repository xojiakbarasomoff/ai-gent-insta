"""MockInstagramProvider — deterministic local provider for tests/dev.

Verifies the subscription challenge against a shared verify token, optionally
authenticates the inbound HMAC signature (only when an app secret is configured),
parses the Meta webhook body, and "sends" outbound replies into an in-memory
outbox. No external/network calls — the MVP and the test-suite run with no Meta
credentials.
"""
from __future__ import annotations

from app.core.logging import get_logger
from app.services.instagram.provider import (
    InstagramProvider,
    ValidationResult,
)
from app.services.instagram.webhook import (
    parse_meta_messages,
    signature_from_headers,
    verify_hmac,
)

log = get_logger("instagram.mock")


class MockInstagramProvider(InstagramProvider):
    name = "mock"

    def __init__(self, *, verify_token: str = "", app_secret: str = "") -> None:
        self._verify_token = verify_token
        self._app_secret = app_secret
        # Outbound replies captured for inspection in tests/dev. (sender, text)
        self.outbox: list[tuple[str, str]] = []

    def verify_subscription(self, *, mode, token, challenge):
        # When no verify token is configured, accept any subscribe handshake (dev).
        if mode == "subscribe" and (not self._verify_token or token == self._verify_token):
            return challenge
        return None

    def validate_signature(self, *, headers: dict, body: bytes) -> ValidationResult:
        # Only enforce the signature when an app secret is configured.
        if not self._app_secret:
            return ValidationResult(ok=True)
        if verify_hmac(
            app_secret=self._app_secret,
            body=body,
            signature_header=signature_from_headers(headers),
        ):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, reason="invalid_signature")

    def parse_inbound(self, *, body: bytes):
        return parse_meta_messages(body=body, provider=self.name)

    async def send_text(self, *, recipient_id: str, text: str) -> str:
        self.outbox.append((recipient_id, text))
        ref = f"mock-mid-{len(self.outbox)}"
        # Never log the message text (may echo patient input); only safe identifiers.
        log.info("instagram_mock_reply", recipient_id=recipient_id, ref=ref)
        return ref
