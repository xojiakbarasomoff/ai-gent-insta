# Telegram bot (dental Q&A)

An inbound **Telegram** channel that reuses the SAME pipeline as the
voice/text/Instagram channels: `SafetyGuard` → KB grounding → AI provider →
output review → operator-transfer decision → audit. A patient who messages the
clinic's Telegram bot gets a safe, grounded reply; risky/medical messages
transfer to a human operator. Uzbek + Russian (language auto-detected per
message).

> **Scope (for now): dental only.** The bot runs with a dental-scoped system
> prompt and is seeded with a dental knowledge base (`seed_dental_clinic`).
> Off-topic questions are politely redirected by the model; non-dental clinic
> facts are not in the KB, so the anti-hallucination guard transfers them to a
> human instead of inventing answers.

> Provider-first / mock-first, exactly like Instagram and telephony. The default
> `TELEGRAM_PROVIDER=mock` needs no credentials and never calls the network —
> outbound replies are captured in-memory. The real Telegram Bot API (`bot_api`)
> is opt-in and fails fast without a bot token.

## How a message becomes a conversation

A Telegram chat is modelled as a `CallSession`, keyed by a deterministic id
`tg:<chat_id>`. Repeated messages in one chat continue the same session
(idempotent `start_call`), so the AI keeps context. The user's text NEVER reaches
the LLM before passing the medical `SafetyGuard`.

```
Telegram ──POST──▶ /api/v1/telegram/webhook
                     │  1. (optional) verify X-Telegram-Bot-Api-Secret-Token
                     │  2. parse the Update (skip bot-authored / non-text)
                     │  3. /start, /help -> static dental welcome (no LLM)
                     │  4. else: CallSessionService.handle_message(dental prompt)
                     │  5. send safe reply via the channel provider (sendMessage)
                     ▼
                 TelegramService → CallSessionService → AIService
```

## Endpoints

| Method | Path                         | Purpose                                     |
| ------ | ---------------------------- | ------------------------------------------- |
| POST   | `/api/v1/telegram/webhook`   | Inbound Telegram updates → pipeline → reply |

Telegram delivers updates by POSTing to the webhook URL you register (it has no
GET handshake). When `TELEGRAM_SECRET_TOKEN` is set, every POST must carry a
matching `X-Telegram-Bot-Api-Secret-Token` header, otherwise the request is `403`.

## Going live

Set the env first (see `.env.example` → `.env`, gitignored):
```
TELEGRAM_PROVIDER=bot_api
TELEGRAM_BOT_TOKEN=<BotFather token>
TELEGRAM_SECRET_TOKEN=<a random string you choose>   # webhook mode only, optional
```

There are two transports — pick one:

### A) Long polling (recommended for local dev — no public URL needed)

The poller reuses the exact same pipeline as the webhook and **seeds the dental
KB on startup if empty**, so the bot answers out of the box.

```bash
# with the DB reachable (e.g. docker compose up postgres):
cd backend && python -m app.services.telegram.polling
# or the whole stack incl. the bot:
cd infra && docker compose --profile bot up --build
```

### B) Webhook (production — public HTTPS endpoint)

```bash
# seed the dental KB once:  POST /api/v1/admin/knowledge/seed?dataset=dental
curl "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook?\
url=https://YOUR_HOST/api/v1/telegram/webhook&secret_token=$TELEGRAM_SECRET_TOKEN"
```

> **AI replies:** with the default `AI_PROVIDER=mock` the bot returns KB-grounded
> facts (e.g. exact prices) — correct but terse. For natural phrasing set
> `AI_PROVIDER=gemini` (or `claude`) with the matching API key; safety/grounding
> are identical across providers.

## Security

- The bot token and secret token are **never** logged, echoed in errors, or
  returned by the webhook. The token only appears in the outbound request URL.
- Inbound payloads larger than `TELEGRAM_MAX_PAYLOAD_BYTES` are rejected (`422`).
- Bot-authored messages and non-text updates are skipped.
- A delivery failure is audited (`telegram_reply_failed`) but never crashes the
  webhook — Telegram would otherwise retry the whole update.

## Tests

`backend/app/tests/test_telegram_webhook.py` — secret-token auth, dental pipeline
reply, `/start` welcome, emergency guidance (103, no diagnosis), medicine →
operator transfer, bot-message skip, thread continuity. No network, no real Bot
API.
