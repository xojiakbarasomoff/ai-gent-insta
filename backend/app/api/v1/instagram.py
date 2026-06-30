"""Instagram DM webhook — Meta subscription handshake + inbound message intake.

Thin routes: validation/orchestration lives in InstagramService. The webhook is
public, but the provider authenticates each POST via the X-Hub-Signature-256
HMAC. Secrets/tokens are never logged or returned.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import build_instagram_service, get_session
from app.core.config import settings
from app.core.logging import get_logger
from app.services.instagram.provider import (
    InstagramParseError,
    verify_subscription,
)

router = APIRouter()
log = get_logger("instagram")


@router.get("/webhook")
async def instagram_verify(request: Request) -> Response:
    """Meta subscription handshake: echo hub.challenge when the token matches."""
    params = dict(request.query_params)
    challenge = verify_subscription(
        params=params, expected_token=settings.instagram_verify_token
    )
    if challenge is None:
        raise HTTPException(status_code=403, detail="Verification failed")
    return PlainTextResponse(content=challenge)


@router.post("/webhook")
async def instagram_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """Inbound Instagram messaging webhook: authenticate, then run each DM
    through the AI/safety pipeline and reply. Always returns 200 on success so
    Meta does not retry an already-processed batch."""
    body = await request.body()
    if len(body) > settings.instagram_max_payload_bytes:
        raise HTTPException(
            status_code=422,
            detail=f"Payload exceeds INSTAGRAM_MAX_PAYLOAD_BYTES ({settings.instagram_max_payload_bytes})",
        )
    headers = {k.lower(): v for k, v in request.headers.items()}
    svc = build_instagram_service(session)

    validation = svc.validate_request(headers=headers, body=body)
    if not validation.ok:
        # Do NOT echo the signature/secret; only a safe reason code.
        log.info("instagram_webhook_rejected", reason=validation.reason)
        raise HTTPException(status_code=403, detail="Invalid webhook signature")

    try:
        result = await svc.handle_webhook(headers=headers, body=body)
    except InstagramParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:  # never leak a traceback to the caller
        log.info("instagram_webhook_failed")
        raise HTTPException(status_code=500, detail="Instagram processing failed")

    return JSONResponse(
        content={
            "received": result.received,
            "replied": result.replied,
            "skipped": result.skipped,
            "transfers": result.transfers,
        }
    )
