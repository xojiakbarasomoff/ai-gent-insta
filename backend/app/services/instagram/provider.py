"""InstagramProvider interface + shared dataclasses/errors.

A provider verifies the webhook subscription challenge (GET), authenticates the
inbound POST (HMAC signature), normalizes the Meta webhook body into a list of
InstagramInboundMessage, and sends an outbound text reply. Secrets/tokens are
never logged or returned.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ValidationResult:
    """Outcome of webhook authentication (HMAC signature check)."""

    ok: bool
    reason: Optional[str] = None  # safe, non-sensitive reason string


@dataclass
class InstagramInboundMessage:
    """One normalized inbound Instagram DM, provider-agnostic."""

    provider: str
    sender_id: str  # Instagram-scoped sender id (IGSID)
    recipient_id: Optional[str] = None  # the business IG account id
    text: Optional[str] = None
    message_id: Optional[str] = None  # provider message id (mid)
    timestamp: Optional[int] = None
    is_echo: bool = False  # message sent BY the business account (must be ignored)
    # SAFE subset of the raw payload (never signatures/tokens) for audit/storage.
    raw_metadata: dict = field(default_factory=dict)


class InstagramError(Exception):
    """Base Instagram channel error."""


class InstagramSignatureError(InstagramError):
    """HMAC signature validation failed (-> 403). No secret in the message."""


class InstagramParseError(InstagramError):
    """The provider could not parse the inbound payload (-> 400)."""


class InstagramSendError(InstagramError):
    """Sending an outbound message failed (logged; never crashes the webhook)."""


class InstagramProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def verify_subscription(
        self, *, mode: Optional[str], token: Optional[str], challenge: Optional[str]
    ) -> Optional[str]:
        """Meta GET verification handshake.

        Return the challenge string to echo when mode == "subscribe" and the
        verify token matches; otherwise return None (caller responds 403).
        """
        raise NotImplementedError

    @abstractmethod
    def validate_signature(self, *, headers: dict, body: bytes) -> ValidationResult:
        """Authenticate the inbound POST (X-Hub-Signature-256). Never log the secret."""
        raise NotImplementedError

    @abstractmethod
    def parse_inbound(self, *, body: bytes) -> list[InstagramInboundMessage]:
        """Parse the raw webhook into normalized inbound messages."""
        raise NotImplementedError

    @abstractmethod
    async def send_text(self, *, recipient_id: str, text: str) -> str:
        """Send an outbound text DM. Returns a provider message ref."""
        raise NotImplementedError
