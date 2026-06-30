"""Telegram bot webhook — inbound message intake (dental-scoped Q&A).

Thin route: validation/orchestration lives in TelegramService. The webhook is
public, but the provider can authenticate each POST via Telegram's optional
secret token (X-Telegram-Bot-Api-Secret-Token). Secrets/tokens are never logged
or returned. Telegram retries on non-2xx, so a processed update returns 200.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import build_telegram_service, get_session
from app.core.config import settings
from app.core.logging import get_logger
from app.services.telegram.provider import TelegramParseError

router = APIRouter()
log = get_logger("telegram")


@router.post("/webhook")
async def telegram_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """Inbound Telegram update: authenticate, then run each text message through
    the AI/safety pipeline and reply. Always returns 200 on success so Telegram
    does not retry an already-processed update."""
    body = await request.body()
    if len(body) > settings.telegram_max_payload_bytes:
        raise HTTPException(
            status_code=422,
            detail=f"Payload exceeds TELEGRAM_MAX_PAYLOAD_BYTES ({settings.telegram_max_payload_bytes})",
        )
    headers = {k.lower(): v for k, v in request.headers.items()}
    svc = build_telegram_service(session)

    validation = svc.validate_request(headers=headers, body=body)
    if not validation.ok:
        # Do NOT echo the secret token; only a safe reason code.
        log.info("telegram_webhook_rejected", reason=validation.reason)
        raise HTTPException(status_code=403, detail="Invalid webhook secret token")

    try:
        result = await svc.handle_webhook(headers=headers, body=body)
    except TelegramParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:  # never leak a traceback to the caller
        log.info("telegram_webhook_failed")
        raise HTTPException(status_code=500, detail="Telegram processing failed")

    return JSONResponse(
        content={
            "received": result.received,
            "replied": result.replied,
            "skipped": result.skipped,
            "transfers": result.transfers,
        }
    )
