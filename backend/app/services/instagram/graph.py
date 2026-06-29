"""GraphInstagramProvider — real Meta Graph API provider (opt-in).

Validates Meta's HMAC signature with the App Secret and sends replies via the
Instagram Messaging API. httpx is imported lazily so the mock path never needs
it. Tokens/secrets are never logged. Enable with INSTAGRAM_PROVIDER=graph.
"""
from __future__ import annotations

from app.core.logging import get_logger
from app.services.instagram.provider import (
    InstagramProvider,
    InstagramSendError,
    ValidationResult,
)
from app.services.instagram.webhook import (
    parse_meta_messages,
    signature_from_headers,
    verify_hmac,
)

log = get_logger("instagram.graph")


class GraphInstagramProvider(InstagramProvider):
    name = "graph"

    def __init__(
        self,
        *,
        verify_token: str,
        app_secret: str,
        access_token: str,
        ig_account_id: str,
        graph_api_base: str = "https://graph.facebook.com/v21.0",
        timeout: float = 15.0,
    ) -> None:
        self._verify_token = verify_token
        self._app_secret = app_secret
        self._access_token = access_token
        self._ig_account_id = ig_account_id
        self._base = graph_api_base.rstrip("/")
        self._timeout = timeout

    def verify_subscription(self, *, mode, token, challenge):
        if mode == "subscribe" and token == self._verify_token:
            return challenge
        return None

    def validate_signature(self, *, headers: dict, body: bytes) -> ValidationResult:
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
        import httpx  # lazy import — only on the real Graph path

        url = f"{self._base}/{self._ig_account_id}/messages"
        payload = {
            "recipient": {"id": recipient_id},
            "message": {"text": text},
            "messaging_type": "RESPONSE",
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    url,
                    params={"access_token": self._access_token},
                    json=payload,
                )
                resp.raise_for_status()
                ref = str(resp.json().get("message_id") or "")
        except Exception as exc:  # never surface the token/traceback to the caller
            raise InstagramSendError("instagram send failed") from exc
        # Never log the token or the message text; only safe identifiers.
        log.info("instagram_reply_sent", recipient_id=recipient_id, ref=ref)
        return ref
