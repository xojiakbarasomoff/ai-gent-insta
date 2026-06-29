"""Instagram Direct Messaging webhook.

Thin routes: validation/orchestration lives in InstagramService. The webhook is
public but Meta authenticates the POST via X-Hub-Signature-256 (HMAC) and the GET
subscription handshake via a verify token. Secrets are never logged or returned.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import build_instagram_service, get_instagram_provider, get_session
from app.core.config import settings
from app.core.logging import get_logger
from app.services.instagram.mock import MockInstagramProvider
from app.services.instagram.provider import (
    InstagramParseError,
    InstagramSignatureError,
)

router = APIRouter()
log = get_logger("instagram")


@router.get("/webhook")
async def instagram_verify(request: Request) -> Response:
    """Meta subscription handshake — echo hub.challenge when the token matches."""
    params = request.query_params
    provider = get_instagram_provider()  # verification needs no DB
    challenge = provider.verify_subscription(
        mode=params.get("hub.mode"),
        token=params.get("hub.verify_token"),
        challenge=params.get("hub.challenge"),
    )
    if challenge is None:
        raise HTTPException(status_code=403, detail="verification failed")
    return PlainTextResponse(content=challenge)


async def _process(request: Request, session: AsyncSession, *, provider=None) -> Response:
    body = await request.body()
    if len(body) > settings.instagram_max_payload_bytes:
        raise HTTPException(
            status_code=422,
            detail=f"Payload exceeds INSTAGRAM_MAX_PAYLOAD_BYTES ({settings.instagram_max_payload_bytes})",
        )
    headers = {k.lower(): v for k, v in request.headers.items()}
    svc = build_instagram_service(session, provider=provider)
    try:
        result = await svc.handle_inbound(headers=headers, body=body)
    except InstagramSignatureError:
        raise HTTPException(status_code=403, detail="Invalid webhook signature")
    except InstagramParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:  # never leak a traceback to Meta
        log.info("instagram_processing_failed")
        raise HTTPException(status_code=500, detail="Instagram processing failed")
    return JSONResponse(
        content={
            "processed": result.processed,
            "turns": [
                {
                    "sender_id": t.sender_id,
                    "action": t.action,
                    "transferred": t.transferred,
                    "language": t.language,
                    "delivered": t.delivered,
                }
                for t in result.turns
            ],
        }
    )


@router.post("/webhook")
async def instagram_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """Provider-configured inbound webhook (INSTAGRAM_PROVIDER)."""
    return await _process(request, session)


@router.post("/mock/inbound")
async def instagram_mock_inbound(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """Local-testing entrypoint that always uses the mock provider."""
    provider = MockInstagramProvider(
        verify_token=settings.instagram_verify_token,
        app_secret=settings.instagram_app_secret,
    )
    return await _process(request, session, provider=provider)
