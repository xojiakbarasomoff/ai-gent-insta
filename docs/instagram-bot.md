# Instagram DM bot

An inbound Instagram **Direct message** channel that reuses the SAME pipeline as
the voice/text channels: `SafetyGuard` → KB grounding → AI provider → output
review → operator-transfer decision → audit. A patient who DMs the clinic's
Instagram account gets a safe, grounded reply; risky/medical messages transfer
to a human operator. Uzbek + Russian (language auto-detected per message).

> Provider-first / mock-first, exactly like telephony and the voice layer. The
> default `INSTAGRAM_PROVIDER=mock` needs no credentials and never calls the
> network — outbound replies are captured in-memory. The real Meta Graph API
> (`graph`) is opt-in and fails fast without an app secret + page access token.

## How a DM becomes a conversation

A `(business account, user)` DM thread is modelled as a `CallSession`, keyed by a
deterministic id `ig:<account_id>:<sender_id>`. Repeated messages in one thread
continue the same session (idempotent `start_call`), so the AI keeps context.
The user's text NEVER reaches the LLM before passing the medical `SafetyGuard`.

```
Meta webhook ──POST──▶ /api/v1/instagram/webhook
                         │  1. verify X-Hub-Signature-256 (HMAC-SHA256)
                         │  2. parse text DMs (skip echoes / non-text / receipts)
                         │  3. per message: CallSessionService.handle_message()
                         │  4. send safe reply via the channel provider
                         ▼
                    InstagramService → CallSessionService → AIService
```

## Endpoints

| Method | Path                          | Purpose                                            |
| ------ | ----------------------------- | -------------------------------------------------- |
| GET    | `/api/v1/instagram/webhook`   | Meta subscription handshake (echoes `hub.challenge`) |
| POST   | `/api/v1/instagram/webhook`   | Inbound messaging events → pipeline → reply        |

`GET` returns the `hub.challenge` only when `hub.mode=subscribe` and
`hub.verify_token` matches `INSTAGRAM_VERIFY_TOKEN`; otherwise `403`.

`POST` is authenticated by the provider:
- signature mismatch → `403` (the signature/secret is never echoed),
- malformed JSON → `400`,
- oversized body → `422` (`INSTAGRAM_MAX_PAYLOAD_BYTES`),
- success → `200` with `{received, replied, skipped, transfers}`.

## Local testing (no Meta account)

With the default mock provider and no `INSTAGRAM_APP_SECRET`, the signature is not
enforced, so you can POST a sample payload directly:

```bash
curl -X POST http://localhost:8000/api/v1/instagram/webhook \
  -H 'Content-Type: application/json' \
  -d '{"object":"instagram","entry":[{"id":"ACCT","messaging":[
        {"sender":{"id":"USER"},"recipient":{"id":"ACCT"},
         "message":{"mid":"m1","text":"Klinika manzili qayerda?"}}]}]}'
```

The mock provider captures the reply in-memory (asserted in
`app/tests/test_instagram_webhook.py`). Run the channel tests:

```bash
cd backend && pytest app/tests/test_instagram_webhook.py
```

## Going live (Meta Graph API)

1. Create a Meta app, add the **Instagram** product, connect a Professional/Business
   IG account, and subscribe to the `messages` webhook field.
2. Set:
   ```
   INSTAGRAM_PROVIDER=graph
   INSTAGRAM_APP_SECRET=<app secret>          # verifies X-Hub-Signature-256
   INSTAGRAM_VERIFY_TOKEN=<your handshake token>
   INSTAGRAM_PAGE_ACCESS_TOKEN=<page/IG token> # Send API
   ```
3. Point the Meta webhook callback URL at `https://<public-host>/api/v1/instagram/webhook`
   (use the same `PUBLIC_BASE_URL` host you expose for Twilio, e.g. ngrok).
4. `graph` mode always enforces the HMAC signature and sends replies via
   `POST {GRAPH}/{API_VERSION}/me/messages`. The access token is never logged.

## Safety & privacy

- Same mandatory medical-safety guard as every channel: no diagnosis, no
  medicine/dosage, emergencies get the verbatim 103 guidance, risky cases
  transfer to an operator.
- Audit events: `instagram_message_received`, `instagram_reply_sent`,
  `instagram_reply_failed`. Message **text** is never written to audit metadata.
- Secrets (`INSTAGRAM_APP_SECRET`, `INSTAGRAM_PAGE_ACCESS_TOKEN`) are never logged
  or returned in error responses.

## Known limitations (MVP)

- Text DMs only — attachments, reactions and story replies are ignored.
- No per-`mid` dedup store yet: Meta retries a failed batch, so a delivered reply
  whose webhook response was lost could be reprocessed. The thread→session mapping
  is idempotent, but a duplicate inbound `mid` would produce a duplicate reply.
  (Follow-up: persist processed `mid`s.)
