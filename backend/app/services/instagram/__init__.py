"""Instagram Direct Messaging channel (text-first, mock-default).

Reuses the existing AI/safety/transfer pipeline (CallSessionService): an inbound
Instagram DM is routed exactly like a call turn, and the reply is sent back via
the Instagram provider. The mock provider needs no Meta credentials, so the MVP
and the test-suite run with no external calls.
"""
