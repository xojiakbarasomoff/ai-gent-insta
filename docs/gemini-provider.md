# Gemini AI provider

Google Gemini is available as a drop-in `AIProvider` alongside the default mock
and Claude. It is **opt-in**: `AI_PROVIDER=gemini`. The mock provider stays the
default for tests/dev/CI, so nothing changes until you enable it.

## Enable

```bash
pip install google-genai           # SDK only needed when actually using gemini
```

```env
AI_PROVIDER=gemini
GOOGLE_API_KEY=<your key>           # fails fast at startup if empty
GEMINI_MODEL=gemini-2.0-flash       # low-latency default; good for chat
```

`get_ai_provider()` fails fast with a clear error if `AI_PROVIDER=gemini` but
`GOOGLE_API_KEY` is unset.

## Same safety contract as Claude

`GeminiAIProvider` uses the SHARED `build_grounded_system()` helper, so the
medical-faithfulness rules and KB grounding are byte-for-byte identical to the
Claude provider:

- clinic facts (address, hours, price, doctor, service) come ONLY from the KB,
- no diagnosis, no medicine/dosage/treatment,
- emergencies → 103,
- short, phone/DM-friendly replies.

The provider only generates text; the `SafetyGuard` (input) and `SafetyReviewer`
(output) in `AIService` still gate every turn, regardless of provider.

## Design notes

- Roles are mapped `assistant → model` (Gemini uses `user`/`model`).
- The system prompt is passed via `config.system_instruction`; `max_output_tokens`
  and optional `temperature` come from `AI_MAX_TOKENS` / `AI_TEMPERATURE`.
- The client is injectable and lazily created, and `generate()` passes config as
  plain dicts — so unit tests run with a fake client and **without the SDK
  installed** (`app/tests/test_gemini_provider.py`).
- Timeouts map to `ProviderTimeoutError`; any other failure maps to
  `ProviderError` with NO secret/payload in the message. Both are caught by
  `AIService` and turned into a safe operator transfer.

## Test

```bash
cd backend && pytest app/tests/test_gemini_provider.py
```
