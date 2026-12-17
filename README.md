# Wrang — Telegram collections pilot

AI collections assistant for Indian MSME wholesalers. Owners chat with the assistant
on Telegram to chase overdue payments from their buyer shops. The assistant never
computes money figures — every total, score, aging bucket and discount comes from a
deterministic MCP tool. Payments settle only through a signature-verified Razorpay
webhook.

Architecture decisions and the canonical P1–P5 prompt text live in
[`docs/decisions.md`](docs/decisions.md).

## Hard invariants

1. **Channel-agnostic core.** Platform code lives only in `app/channels/`. Nothing
   outside that directory imports `aiogram` (`tests/test_invariants.py` enforces it).
2. **MCP tools only.** Core code calls tools exclusively through `app/mcp_client.py`.
   Each server lives under `mcp_servers/` and runs over stdio.
3. **Deterministic numbers.** The LLM formats tool output; it never computes totals,
   scores, aging or discounts. P4 output with mismatched math is rejected and replaced
   with a deterministic message.
4. **No unpaid verification.** A shop saying "paid" creates a `payment_claim`; only a
   verified Razorpay `payment.captured` webhook (or owner `allocate_payment`) settles.
   There is no `mark_paid` tool.
5. **Approval gate.** `draft_campaign` creates `pending_approval`; `send_campaign`
   requires a recorded approval after the draft, within 60 minutes. Double approve is
   idempotent; expired campaigns must be re-drafted.
6. **No product name to shops.** Customer-facing messages use `BUSINESS_NAME`; the
   adapter sanitizes any accidental "Wrang" mention.
7. **Server-side allowlist.** Owner identity is checked against `owner_users` /
   `OWNER_TELEGRAM_IDS` by Telegram user id, never by prompt text.

## Layout

```
app/
  main.py                  FastAPI entry (webhooks, dev simulator, scheduler lifespan)
  config.py                pydantic-settings env config
  mcp_client.py            stdio MCP client + tool allowlist/catalog
  core/                    router, owner_orchestrator, customer_handler, approval_gate,
                           idempotency, audit, scheduler
  llm/                     Sarvam client, JSON protocol loop, P5 fallback, P4 drafter,
                           prompts/p1..p5 (Python constants)
  channels/                base interface, factory, telegram_adapter (only aiogram import)
  models/                  SQLAlchemy 2 async models
  services/                ledger_import (CSV/XLSX), razorpay_client, webhook_verify
  api/                     webhooks_razorpay, webhooks_telegram
mcp_servers/
  common/                  db session, business scope, envelope, money, ledger calc
  ledger/                  find_shop, get_outstanding, get_shop_score, get_business_summary
  campaigns/               plan_collection_campaign, draft_campaign, send_campaign,
                           get_campaign_status
  payments/                create_payment_link, record_payment_claim, get_payment_status,
                           get_unverified_claims, allocate_payment, mark_payment_reversed
  messaging/               send_outbound (routes via channel factory)
scripts/                   seed, eval_owner, eval_customer, simulate_customer
alembic/                   migration 0001 initial, 0002 payment_links, 0003 collection_paused
docs/                      decisions.md, runbook.md, prompts.md, channel-migration.md
tests/                     invariants, scoring, approval/platform, webhooks, llm/customer
```

## Run locally

Requirements: Python 3.12, [`uv`](https://docs.astral.sh/uv/), Docker (for Postgres), and
optionally `ngrok`/`cloudflared` for a public webhook tunnel.

```bash
uv sync --all-groups
cp .env.example .env
```

Fill real secrets locally and never commit `.env`. Host commands (`alembic`, `seed`,
backup/restore) use `DATABASE_URL=postgresql+asyncpg://wrang:<password>@localhost:5433/wrang`
(host port **5433**; password matches `POSTGRES_PASSWORD`, default `wrang`). The app
container overrides `DATABASE_URL` to `db:5432` on the Docker network.

Start the full stack (Postgres + app + Caddy) with `scripts/local_up.sh`, apply
migrations, and seed:

```bash
scripts/local_up.sh
uv run alembic upgrade head
uv run python -m scripts.seed
```

Stop the stack with `scripts/local_down.sh`. To run only the API on the host (webhooks +
daily summary scheduler):

```bash
uv run uvicorn app.main:app --reload --port 8000
```

Check health: `curl http://localhost:8000/health`. Run local preflight checks with
`uv run python scripts/doctor.py`.

Interactive zsh treats `#` as arguments unless `setopt interactivecomments` is set; use
the scripts above or plain commands without inline `#` comments.

### Tests and evals

```bash
uv run pytest -q
uv run ruff check app mcp_servers scripts tests
uv run python scripts/eval_owner.py
uv run python scripts/eval_customer.py
uv run python scripts/simulate_customer.py
```

Pytest runs on isolated SQLite and needs no external services. `eval_owner.py` covers 20
owner utterances (expected tool+args); `eval_customer.py` covers 15 shop replies (expected
intent).

`eval_owner.py` and `eval_customer.py` call Sarvam live and print a pass count; without
`SARVAM_API_KEY` they print the loaded case count and exit 0. `simulate_customer.py`
falls back to a scripted offline classifier/drafter when no key is set.

### Webhooks and Razorpay test mode

The API exposes:

- `POST /webhooks/razorpay` — raw-body HMAC-SHA256 checked against
  `RAZORPAY_WEBHOOK_SECRET`; idempotent by `(event.id, payment.id)`; returns 200 fast
  and processes in a background task.
- `POST /webhooks/telegram/owner` and `POST /webhooks/telegram/customer` — verify
  `X-Telegram-Bot-Api-Secret-Token` against `TELEGRAM_WEBHOOK_SECRET`.
- `POST /dev/simulate/razorpay` — only when `ENV=dev`. Signs a fake event with the test
  secret and processes it. Body: `{"event_type":"captured|failed|refund","amount":5000,
  "invoice_ids":["..."],"shop_id":"...","payment_id":"..."}`.

Expose localhost with a tunnel and point Razorpay test-mode webhooks at
`https://<tunnel-host>/webhooks/razorpay` (or use the dev simulator):

```bash
ngrok http 8000
curl -X POST http://localhost:8000/dev/simulate/razorpay \
  -H 'content-type: application/json' \
  -d '{"event_type":"captured","amount":45000,"invoice_ids":["<invoice_id>"],"shop_id":"<shop_id>"}'
```

### Environment variables

All variables are in `.env.example` and `app/config.py`: `ENV`, `PRODUCT_NAME`,
`DATABASE_URL`, `SARVAM_API_KEY`, `SARVAM_MODEL`, `SARVAM_BASE_URL`,
`TELEGRAM_OWNER_BOT_TOKEN`, `TELEGRAM_CUSTOMER_BOT_TOKEN`,
`TELEGRAM_WEBHOOK_SECRET`, `OWNER_TELEGRAM_IDS` (comma-separated),
`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`,
`RAZORPAY_TEST_MODE`, `BUSINESS_ID`, `BUSINESS_NAME`, `DAILY_SUMMARY_HOUR_IST`.

Empty optional values are ignored. Without Razorpay keys in `ENV=dev`, payment links
are simulated (`https://rzp.io/l/dev_*`). Without Telegram tokens in `ENV=dev`, the
memory adapter records outbound messages instead of sending them.

### Seed data

`scripts/seed.py` creates 15 shops and 50 invoices deterministically: 5 Reliable
(outstanding ₹1.51L), 5 Okay (₹0.70L), 3 Risky with disputes, 2 new shops;
80% Hinglish / 20% English; 31 historical captured payments. Total open outstanding
₹2.74L. The 2 new shops have no paid history and fewer than 5 invoices, which triggers
the "new" label intentionally; see `docs/decisions.md` for the seed breakdown and the
new-shop definition caveat.

## Operational docs

- [`docs/runbook.md`](docs/runbook.md) — go-live checklist, webhook setup, incident
  procedures, approval/dispute handling.
- [`docs/prompts.md`](docs/prompts.md) — P1–P5 versions, temperatures, fallbacks.
- [`docs/channel-migration.md`](docs/channel-migration.md) — adding WhatsApp or another
  channel without touching core.
