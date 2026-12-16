# Channel migration note — adding WhatsApp (or any new channel)

The core is channel-agnostic. Platform code lives only in `app/channels/`; the only
current platform implementation is `telegram_adapter.py` (the only file importing
`aiogram`, enforced by `tests/test_invariants.py`).

## Frozen interface (`app/channels/base.py`)

- `InboundMessage`: `channel, business_id, chat_id, sender_id, role, text, attachments,
  action, raw`.
- `OutboundMessage`: `channel, chat_id, kind, text, actions, document_url`, where
  `kind` is `"text" | "buttons" | "document"`.
- `action_button(label, id, entity_id)` produces a platform-neutral button. Telegram
  renders `callback_data = action:<id>:<entity_id>`; `owner_orchestrator` parses that
  action id server-side and validates the campaign against the database.
- `ChannelAdapter`: `async send(OutboundMessage) -> None` and
  `parse_inbound(raw) -> InboundMessage`.

## What the new adapter must do

1. Read settings from `app/config.py` (add env vars for the new provider there, not in
   core).
2. Implement `send`:
   - `text` → plain message.
   - `buttons` → native buttons if the platform supports them; otherwise fall back to a
     numbered text menu (the Telegram adapter already falls back on send failure). The
     reply must map back to the same `action:<id>:<entity_id>` semantics so
     `owner_orchestrator` needs no changes.
   - `document` → send `document_url`, optionally prefixed by `text`.
3. Implement `parse_inbound` from the provider webhook payload into `InboundMessage`,
   mapping sender/chat ids to strings and extracting attachment descriptors (for ledger
   import the descriptor must expose a file id that the adapter can download).
4. Register the adapter channels in `app/channels/factory.py` (or let the factory build
   them from settings) next to `telegram_owner` / `telegram_customer`:
   - owner channel name contains `owner`;
   - customer channel name contains `customer`.
   Routing in `mcp_servers/messaging/server.py` relies on that naming, and role lookup
   in `app/core/router.py` maps inbound ids to `owner_users` / `shops.<chat_id column>`.
   Add a shop contact column + migration if the provider id is not `telegram_chat_id`.
5. Add a thin webhook route in `app/api/` that verifies the provider signature/secret
   (constant-time), parses the raw event, and dispatches to `handle_owner_message` or
   `handle_customer_message` through an `MCPClient`. No routing/LLM logic goes in the
   adapter.
6. Add adapter-specific tests (parse inbound message + callback button, send with and
   without native buttons). Keep `tests/test_invariants.py` passing: no provider SDK
   import outside `app/channels/`.

## Prompts and tools

Prompts already say "buttons" and "cards" generically and never mention Telegram. Tools
take `chat_id` as a string and `messaging.send_outbound` routes via the factory, so a
WhatsApp adapter requires **no prompt, orchestrator, tool, or approval-gate changes**.
Shop-facing text remains platform-neutral; the `business_name` rule and "Wrang" brand
sanitization are applied in the core before sending.

## Known gaps to solve when WhatsApp is in scope

- Interactive button/template message approval (WhatsApp business templates) for the
  first outbound reminder — campaigns may need a template variant of `send`.
- Webhook payload shape for replies/statuses is different; normalize in the adapter.
- Attachment download APIs differ; implement `download_file`-equivalent on the new
  adapter and point the owner import route at it.
- Media/voice notes and read receipts are out of pilot scope; ignore unknown events.
