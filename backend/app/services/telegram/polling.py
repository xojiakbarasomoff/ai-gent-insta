"""Long-polling runner for the Telegram bot (local dev without a public webhook).

Reuses the SAME TelegramService pipeline as the webhook route, so the safety /
KB grounding / operator-transfer behaviour is identical — only the transport
differs (getUpdates instead of an inbound HTTPS webhook). Each update is handled
in its own DB session. Updates fetched from getUpdates are already authenticated
by the bot token, so the secret-token check is not applied here.

Run (with the DB reachable and TELEGRAM_PROVIDER=bot_api):
    cd backend && python -m app.services.telegram.polling
"""
from __future__ import annotations

import asyncio
import json
import signal

from app.api.deps import build_telegram_service, get_telegram_provider
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.logging import get_logger
from app.services.knowledge.seed_dental import seed_dental_clinic
from app.services.telegram.provider import BotApiTelegramProvider

log = get_logger("telegram.polling")


async def _ensure_dental_kb() -> None:
    """Seed the dental knowledge base if the KB is empty (idempotent), so the bot
    can ground dental answers out of the box."""
    async with SessionLocal() as session:
        inserted = await seed_dental_clinic(session)
        await session.commit()
        if inserted:
            log.info("telegram_dental_kb_seeded", inserted=inserted)


async def run_polling(*, poll_timeout: int = 25) -> None:
    if settings.telegram_provider != "bot_api":
        raise RuntimeError("Polling requires TELEGRAM_PROVIDER=bot_api")
    provider = get_telegram_provider()
    if not isinstance(provider, BotApiTelegramProvider):
        raise RuntimeError("Polling requires the Bot API provider (set a bot token)")

    await _ensure_dental_kb()
    # getUpdates and a webhook are mutually exclusive — drop any webhook first.
    await provider.delete_webhook()
    log.info("telegram_polling_started")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows ProactorEventLoop: rely on KeyboardInterrupt instead

    offset: int | None = None
    failures = 0
    while not stop.is_set():
        try:
            updates = await provider.get_updates(offset=offset, timeout=poll_timeout)
            failures = 0
        except Exception:  # network/API error -> escalating back-off, keep retrying
            failures += 1
            backoff = min(60, 3 * failures)
            # Surface a persistent outage loudly (e.g. 409 webhook conflict or a
            # revoked token never self-heal) so it doesn't look "up but idle".
            if failures == 1 or failures == 5 or failures % 20 == 0:
                log.warning(
                    "telegram_getupdates_failing",
                    consecutive=failures,
                    backoff_seconds=backoff,
                )
            await asyncio.sleep(backoff)
            continue
        for update in updates:
            offset = int(update["update_id"]) + 1
            await _process_one(provider, update)
    log.info("telegram_polling_stopped")


async def _process_one(provider: BotApiTelegramProvider, update: dict) -> None:
    body = json.dumps(update).encode("utf-8")
    async with SessionLocal() as session:
        svc = build_telegram_service(session, provider=provider)
        try:
            await svc.handle_webhook(headers={}, body=body)
        except Exception:  # one bad update must not kill the poll loop
            log.info("telegram_update_failed", update_id=update.get("update_id"))


def main() -> None:
    try:
        asyncio.run(run_polling())
    except KeyboardInterrupt:
        log.info("telegram_polling_interrupted")


if __name__ == "__main__":
    main()
