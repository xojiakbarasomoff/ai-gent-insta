"""Run the Telegram bot locally WITHOUT Docker/Postgres (SQLite + long polling).

Quick local demo of the dental bot. Reuses the SAME pipeline as the webhook, but
stores data in a local SQLite file so you don't need Docker or Postgres running.

Usage (PowerShell):
    cd backend
    python run_telegram_local.py

Secrets: the bot token is read from the gitignored ../.env (never hardcoded).
Replies use AI_PROVIDER (default mock -> KB facts). Set AI_PROVIDER=gemini|claude
+ the matching API key in ../.env for natural phrasing. Ctrl+C to stop.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_root_env() -> None:
    """Populate os.environ from the gitignored repo-root .env (keeps the token
    out of source). Real environment variables take precedence."""
    env_path = _REPO_ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.split("#", 1)[0].strip())


# Configure the environment BEFORE importing the app (settings are cached).
_load_root_env()
os.environ.setdefault("TELEGRAM_PROVIDER", "bot_api")
# Local SQLite file instead of the Docker Postgres host (unreachable off-Docker).
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/telegram_bot.db")


async def _create_tables() -> None:
    """Create the relational tables on SQLite (skip the pgvector-only table)."""
    from app.core.db import Base, engine
    # Import models so they register on Base.metadata.
    from app.models.admin_user import AdminUser  # noqa: F401
    from app.models.appointment import Appointment  # noqa: F401
    from app.models.audio_recording import AudioRecording  # noqa: F401
    from app.models.audit_log import AuditLog  # noqa: F401
    from app.models.booking import Booking  # noqa: F401
    from app.models.call import Call  # noqa: F401
    from app.models.callback_task import CallbackTask  # noqa: F401
    from app.models.customer import Customer  # noqa: F401
    from app.models.doctor import Doctor  # noqa: F401
    from app.models.knowledge_item import KnowledgeItem  # noqa: F401
    from app.models.notification_log import NotificationLog  # noqa: F401
    from app.models.telephony_call import TelephonyCall  # noqa: F401
    from app.models.telephony_stream import TelephonyStream  # noqa: F401
    from app.models.transcript import Transcript  # noqa: F401

    skip = {"knowledge_chunks"}  # pgvector type — unsupported on SQLite
    tables = [t for t in Base.metadata.sorted_tables if t.name not in skip]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))


async def main() -> None:
    Path("./data").mkdir(exist_ok=True)
    await _create_tables()
    from app.services.telegram.polling import run_polling

    print("Telegram bot (dental) is polling. Send /start to @ai_v_agent_bot. Ctrl+C to stop.")
    await run_polling()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")
