# Runbook — Telegram collections pilot

## Local Mac pilot

Pilot runs on a single MacBook: Docker Compose (app + Postgres + Caddy) on port 8000,
exposed through a Cloudflare Quick Tunnel (or a Named Tunnel if you have a domain).
Everything below is copy-pasteable.

### Prerequisites

- macOS 13+.
- Docker Desktop with at least 4 GB RAM allocated (Settings → Resources).
- `cloudflared` and `uv` installed (`brew install cloudflared uv`).
- A Cloudflare domain/zone is **optional** and only needed for a stable Named Tunnel;
  Quick Tunnel needs no domain.

### Troubleshooting

- **`bind: address already in use` on 5432** — On macOS, EDB PostgreSQL 18 at
  `/Library/PostgreSQL/18/bin/postgres` often occupies 5432 and is not managed by
  Homebrew. Wrang uses host port **5433** for its Postgres container. Host
  `alembic`/`seed` must use `localhost:5433`; app container uses `db:5432`. Verify:
  ```bash
  sudo lsof -nP -iTCP:5432 -sTCP:LISTEN
  grep -nE '^(POSTGRES|DATABASE_URL)' .env
  docker compose config | grep -A3 DATABASE_URL
  curl -i http://localhost:8000/health
  ```
  `uv run python scripts/doctor.py` checks all of the above and prints fixes. Do not map
  the host port back to 5432, and do not stop the host EDB PostgreSQL 18 process.
- **`password authentication failed for user "wrang"`** — host `DATABASE_URL` is hitting
  EDB on 5432 or its password does not match `POSTGRES_PASSWORD`; use
  `postgresql+asyncpg://wrang:<password>@localhost:5433/wrang` (percent-encode special
  characters such as `@` as `%40`).
- **zsh `#` comments** — interactive zsh treats `#` as arguments unless
  `setopt interactivecomments` is set. The commands below avoid inline `#` comments;
  prefer `scripts/local_up.sh` and `scripts/local_down.sh`.

### Quick Tunnel (no domain required)

```bash
cloudflared tunnel --url http://localhost:8000
```

It prints `https://<random>.trycloudflare.com`. That URL is what Telegram and Razorpay
webhooks point at.

> **Quick Tunnel URLs rotate.** Every restart of `cloudflared` produces a new hostname.
> After each restart you must:
> 1. Re-run the two `setWebhook` commands with the new URL.
> 2. Update the Razorpay webhook endpoint URL in the Razorpay dashboard.
>
> Named tunnels (stable URL) require adding a domain/zone to your Cloudflare account
> first. If you have no domain, use Quick Tunnel and accept the URL rotation during the
> pilot.

`scripts/install_launchd.sh --quick-tunnel` supervises Docker Compose and the daily backup
only; run `cloudflared tunnel --url http://localhost:8000` manually in a terminal and
keep it running. Without `--quick-tunnel`, `install_launchd.sh` requires a
`CLOUDFLARED_TUNNEL` value and only works for a **named** tunnel.

### Named Tunnel (requires a Cloudflare zone)

```bash
cloudflared tunnel login
cloudflared tunnel create wrang-pilot
cloudflared tunnel route dns wrang-pilot wrang.<yourdomain>
```

Write `~/.cloudflared/config.yml`:

```yaml
tunnel: wrang-pilot
credentials-file: /Users/<your-user>/.cloudflared/<tunnel-uuid>.json
ingress:
  - hostname: wrang.<yourdomain>
    service: http://localhost:8000
  - service: http_status:404
```

Replace `<tunnel-uuid>.json` with the file printed by `cloudflared tunnel create
wrang-pilot` (in `~/.cloudflared/`). Do not automate `cloudflared tunnel login` or DNS —
both need your Cloudflare login.

### First run

Fill `.env` (never commit it):

- `DATABASE_URL=postgresql+asyncpg://wrang:<password>@localhost:5433/wrang` — host port
  5433; password matches `POSTGRES_PASSWORD` (default `wrang`).
- `SARVAM_API_KEY` — https://dashboard.sarvam.ai → API keys.
- `TELEGRAM_OWNER_BOT_TOKEN`, `TELEGRAM_CUSTOMER_BOT_TOKEN` — @BotFather → /newbot.
- `TELEGRAM_WEBHOOK_SECRET` — any random string (also passed to `setWebhook`).
- `OWNER_TELEGRAM_IDS` — numeric Telegram user id from @userinfobot.
- `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` — Razorpay dashboard → API keys (test mode).
- `RAZORPAY_WEBHOOK_SECRET` — Razorpay dashboard → Webhooks (same value there).
- `BUSINESS_ID`, `BUSINESS_NAME` — your business; keep `RAZORPAY_TEST_MODE=true`.
- `METRICS_BASIC_AUTH` — optional `user:pass` protecting `/metrics`.
- `SENTRY_DSN` — optional Sentry project DSN.

```bash
cp .env.example .env
uv sync --all-groups
scripts/local_up.sh
uv run alembic upgrade head
uv run python -m scripts.seed
uv run python scripts/doctor.py
```

Seeded shops start with `telegram_chat_id = NULL` (unlinked). To link one explicit
dev shop during seeding, use `uv run python -m scripts.seed --dev-shop-chat-id <real_chat_id> --dev-shop-name "Sharma Traders"` (or `SEED_DEV_SHOP_CHAT_ID` / `SEED_DEV_SHOP_NAME`). Link other shops from the owner bot with `/link <shop name>`.

Start the Quick Tunnel in its own terminal and leave it running:

```bash
cloudflared tunnel --url http://localhost:8000
```

Install launchd supervision (Docker + daily backup; Quick Tunnel stays manual):

```bash
scripts/install_launchd.sh --quick-tunnel
```

If an earlier attempt bound 5432 or left a dirty local DB, recreate the volume first
(destructive: wipes local pgdata; never run against pilot data):

```bash
docker compose down -v
docker compose up -d --build
```

`install_launchd.sh --quick-tunnel` runs `docker compose up` under launchd with
`caffeinate -dims` and schedules the daily backup, skipping cloudflared. Run
`cloudflared tunnel --url http://localhost:8000` in its own terminal (or use a Named
Tunnel and plain `scripts/install_launchd.sh`, which supervises `cloudflared tunnel run`).
Host Postgres is exposed on port **5433**; inside Compose the app uses `db:5432`.
Stop the stack with `scripts/local_down.sh`.

### Dry run without Razorpay account (Payment Simulator)

Use simulator mode when no Razorpay keys are available. `create_payment_link` and campaign
drafts return clickable `https://<tunnel>/dev/pay/sim_...` links; clicking Success, Failure,
or Refund on that page signs a Razorpay-shaped event and runs it through the exact same
`/webhooks/razorpay` pipeline (HMAC signature check, idempotency, invoice allocation,
partial/over-settlement, campaign target update, and audit log).

Set these values in `.env`:

```bash
ENV=dev
PAYMENT_MODE=simulator
PUBLIC_BASE_URL=https://<trycloudflare-url>
RAZORPAY_WEBHOOK_SECRET=<any random string>
```

`PUBLIC_BASE_URL` must be the current Quick Tunnel URL when testing from a phone; restart
the app after setting it (and after any Quick Tunnel restart, since the URL rotates):

```bash
docker compose restart app
```

Full flow:

1. Owner sends a collection request in Telegram, e.g. "2 lakh urgent".
2. Approve the draft campaign from the owner console.
3. Customer bot receives the link; open `https://<tunnel>/dev/pay/sim_...` (or open it
   locally at `http://localhost:8000/dev/pay/sim_...`).
4. Tap **Simulate Payment Success (UPI)**. The invoice moves to `paid`/`settled`, the
   payment is recorded with `signature_verified=true`, and the campaign target is marked
   paid. Owner `status?` / `get_payment_status` reflects the settlement.
5. Verify the signed webhook was stored and settled:

```bash
docker compose exec -T db psql -U wrang -d wrang -c "select event_id, payment_id, processed_at from processed_webhook_events order by processed_at desc limit 5;"
docker compose exec -T db psql -U wrang -d wrang -c "select id, status, razorpay_payment_id from payments order by created_at desc limit 5;"
docker compose exec -T db psql -U wrang -d wrang -c "select invoice_no, status from invoices order by created_at desc limit 5;"
```

Failure and refund checks:

- **Simulate Payment Failed** triggers `payment.failed`: audited only, invoice stays open,
  link status becomes `failed` (retry Success afterwards to settle).
- **Simulate Refund** triggers `refund.processed`: enabled only after a successful payment;
  it marks the payment `reversed` and reopens the invoice.
- Double-tapping Success (or resubmitting the form) is idempotent: simulated event/payment
  ids are deterministic per link, so no duplicate payment or double settlement occurs.

Guardrails: `PAYMENT_MODE` defaults to `razorpay` in code; `ENV=prod` with
`PAYMENT_MODE=simulator` refuses startup with `ConfigError`; all `/dev/*` routes return 404
when `ENV!=dev`.

### Switching to real Razorpay (test/live)

No code changes are needed: flip `.env` and restart the app. For test mode:

```bash
ENV=dev
PAYMENT_MODE=razorpay
RAZORPAY_KEY_ID=rzp_test_<your-key-id>
RAZORPAY_KEY_SECRET=<your-key-secret>
RAZORPAY_WEBHOOK_SECRET=<same random string as the Razorpay dashboard webhook>
RAZORPAY_TEST_MODE=true
```

```bash
docker compose restart app
```

In Razorpay dashboard → Settings → Webhooks → Add endpoint, set the URL to
`https://<tunnel>/webhooks/razorpay` with the same secret and subscribe to
`payment.captured`, `payment.failed`, `payment_link.paid`, `order.paid`,
`refund.processed`. New `create_payment_link` / campaign send calls now use the Razorpay
API and return real `https://rzp.io/...` short URLs instead of `/dev/pay/sim_...`.

For live mode, use live keys and `RAZORPAY_TEST_MODE=false` (pilot stays test mode). Never
set `PAYMENT_MODE=simulator` with `ENV=prod` (startup fails with `ConfigError`).

### Razorpay webhook setup

In Razorpay dashboard → Settings → Webhooks → Add endpoint:

- URL: `https://<quick-tunnel-url>/webhooks/razorpay` (paste the current Quick Tunnel
  URL, or `https://wrang.<yourdomain>` for a Named Tunnel)
- Secret: same random string as `RAZORPAY_WEBHOOK_SECRET` in `.env`
- Events: `payment.captured`, `payment.failed`, `payment_link.paid`, `order.paid`,
  `refund.processed`

Test from the dashboard: create a ₹1 payment link in test mode, pay with
`success@razorpay`, then open the webhook entry and use **Resend** to replay the event
(duplicates must be ignored). Failures and response codes appear in Razorpay dashboard →
Webhooks → the endpoint's event log, and locally in `/tmp/wrang-pilot.log`,
`/tmp/wrang-pilot.err`, and the `audit_log` table.

### Telegram bot setup (BotFather)

Create two separate bots with @BotFather (`/newbot`). Use `/setname` to name them
**Wrang Owner** and **Wrang Customer** so the two chats are easy to tell apart on a
phone. Set each bot's token to `TELEGRAM_OWNER_BOT_TOKEN` and
`TELEGRAM_CUSTOMER_BOT_TOKEN`; startup fails with `ConfigError` if the tokens are
identical or share the same numeric bot id.

Test with a **second Telegram account**: your own account is the owner (listed in
`OWNER_TELEGRAM_IDS`), and the second account is the shop that opens the customer bot's
link. Never use the owner account to test the customer bot or map that owner id into
`shops.telegram_chat_id`.

### Telegram webhook setup

The app uses webhook mode with fixed routes (the bot token is **not** in the URL path):

Owner bot:

```bash
curl -X POST "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<quick-tunnel-url>/webhooks/telegram/owner","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
```

Customer bot:

```bash
curl -X POST "https://api.telegram.org/bot$TELEGRAM_CUSTOMER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<quick-tunnel-url>/webhooks/telegram/customer","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
```

Check:

```bash
curl -s "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/getWebhookInfo"
```

Replace `<quick-tunnel-url>` with the URL printed by `cloudflared tunnel --url` (or your
Named Tunnel hostname). Quick Tunnel restarts change the hostname, so re-run both
`setWebhook` commands after every restart. Each bot needs the human to open it and tap
`/start` once before Telegram delivers messages. Seeded shops have no Telegram chat id;
link each real shop with `/link <shop name>` from the owner bot (or set
`SEED_DEV_SHOP_CHAT_ID` for one explicit dev shop). Migration `0010` clears legacy
placeholder ids (`900000xxx` or `< 1000000000`) to `NULL` so they are never treated as
deliverable chats.

**Never map an owner Telegram ID as a shop.** The owner ID belongs only to the owner bot;
if the same ID is also stored in `shops.telegram_chat_id`, the customer bot treats that chat
as a shop (showing customer replies) and startup/request logs an `owner_shop_id_overlap`
warning. Keep `shops.telegram_chat_id` for real shop accounts only and use a second Telegram
account to test the customer bot. If you already mapped it, unmap it and relink a real shop
account:

```bash
docker compose exec -T db psql -U wrang -d wrang -c "update shops set telegram_chat_id = null where telegram_chat_id = <owner_telegram_id>;"
```

Inbound updates are queued in memory per chat. Rapid plain-text messages are batched with
`TELEGRAM_DEBOUNCE_SECONDS` (default `0.4s`); slash commands, callbacks and uploads bypass
debounce and run separately in order. Pure punctuation/emoji is ignored as a no-op (it
never calls tools and does not reset a pending text batch). A process restart or crash
drops anything still queued, and `telegram_updates` dedupe rows are kept for 7 days
(startup purges older rows) — so an in-flight update can be lost on restart rather than
retried. Keep the app process stable during chat testing.

### Owner bot latency, telemetry and campaign UX

Deterministic fast paths answer greetings (`Hi`, `/start`), summaries (`summary`,
`overview`, `kitne pending`, `kitne payments baki`), full lists (`Kis kis ke baki hai?`,
`Full list`), overdue lists (`5 overdue`, `top 5 by amount`), inline
callbacks/approvals, and commands (`/score`, `/link`, `/import`, `/template`,
`/addshop`) without calling the LLM. Unknown slash commands return usage help instead of
a data-load error. LLM calls (P1/P5 and non-draft prompts) use lowered `max_tokens`; set
`SARVAM_REASONING_EFFORT` only if the Sarvam model supports it. MCP stdio sessions are
opened once in the app lifespan and reused across turns; calls to a shared server are
serialized with a per-server lock, and a failed session is dropped so the next call
reconnects. Failed MCP tool calls log `mcp_tool_call` with `error_class`, `error_message`,
`args_summary` and a traceback for unexpected errors; `/health` exposes `mcp_last_error`.

Every owner turn logs `owner_turn_timing` with `mcp_ms`, `llm_ms`, `db_ms`, `turn_ms`,
`tool_calls`, `used_fast_path`, `update_id` and `chat_id`. In `ENV=dev`, send
`/debug_latency` to the owner bot for a summary of the last turns (p95, fast-path count,
last rows). Target p95: summary under 4s, draft under 8s.

Slow owner operations send an immediate `⏳ Checking...` message and edit it in place
with the final reply. Owner cards are deterministic (not LLM prose):

- Summary card: totals/buckets, top overdue shops, recovered-this-week, with
  `[Top 5 overdue] [All overdue] [Full list]` buttons.
- Draft card: per-shop amount (no `- 0% =` noise for plain terms), label, days overdue,
  linked/not-linked status, and `[Approve] [Edit terms] [Cancel]` buttons.
- Selection/terms clarifications use inline buttons (`[Top 5 overdue] [All N]
  [Overdue N] [Cancel]`, then `[Plain request] [2% / 3 din] [2% / 7 din] [Custom]`).
  Pending campaign selection, custom-terms and draft state is persisted per chat in
  `interactions` so follow-up turns continue the same campaign flow: after an overdue
  list, phrases like `Send them payment request` / `Bhejo message inhe` / `Inn sabh se
  paise mangu` reuse the listed shops and show the terms buttons.
- The full list is labelled `All pending invoices` and splits `Overdue (N)` from
  `Due today / upcoming (M)` so 0-day items are never called overdue.
- Ordering is deterministic everywhere: default `days_overdue DESC`, then `amount DESC`,
  then `shop_name`; `top N by amount` uses `amount DESC`. Lists display the ordering used,
  and the summary top 5 matches a `draft 5 overdue` draft.

Unlinked shops (NULL or placeholder `< 1000000000` / `900000*`) are caught before approval:
the owner sees `⚠️ N/N shops not linked to Telegram. Approve anyway to save draft?` with
`[Approve] [Cancel] [Show /link commands]`. `send_campaign` reports these as
`telegram_not_linked` (with `/link <shop>` guidance in the reply); real API/send failures
are reported as `delivery_failed`.

### Daily health check

Run every morning (five commands):

```bash
launchctl list | grep wrang
curl -s https://<quick-tunnel-url>/health | jq
ls -lt ~/wrang-backups | head -3
docker compose ps
```

Also check the Razorpay dashboard → Webhooks for failed deliveries in the last 24h.

`/health` returns 200 with `db:"ok"`, `sarvam:"ok|unknown|unreachable"`,
`razorpay_webhook_seen_last_hour` and `business_id`; 503 if the DB probe fails.

### Known limits (be blunt)

- Mac sleep = pilot down. `caffeinate -dims` does not prevent lid-closed sleep on
  battery; the pilot Mac stays open and plugged in, and losing power still takes
  everything offline.
- Single-node Postgres in a Docker volume, no HA, no auto-scaling, no failover.
- If the laptop dies, the pilot is down until restored from the latest backup.
- **Do not onboard a paying customer until migrated to a VPS.**
- VPS migration path (no code changes): install Docker + cloudflared on the VPS, copy
  the repo and `.env`, start the same `docker compose up -d --build`, restore the latest
  backup if needed, and point a Named Tunnel (or a fresh Quick Tunnel) at the VPS. A
  Named Tunnel needs a Cloudflare zone; Quick Tunnel works without one but rotates URLs.

### Recovery playbook

- **Webhook down / payments not updating**: for Quick Tunnel check the terminal running
  `cloudflared tunnel --url http://localhost:8000` (if it restarted, re-run Telegram
  `setWebhook` and update the Razorpay endpoint URL to the new hostname); for Named
  Tunnel check `cloudflared tunnel info wrang-pilot`. Check the app with
  `docker compose logs app --tail 100`; fix the tunnel/app, then re-send the missed event
  from the Razorpay dashboard (Webhooks → event → Resend).
- **DB corrupted / bad data**: stop writes (`docker compose stop app`), restore with
  `scripts/restore.sh ~/wrang-backups/<file>.sql.gz --target-db wrang`, then confirm with
  `docker compose exec -T app uv run alembic current` and `docker compose start app`.
- **Owner chat shows shop/customer replies or the wrong bot answers**: check the logs for
  `owner_shop_id_overlap` and unmap that owner id from shops (`update shops set
  telegram_chat_id = null where telegram_chat_id = <owner_telegram_id>;`), then test the
  customer bot from a second Telegram account. Confirm each bot has its own token, its
  webhook points at its own path (`/webhooks/telegram/owner` vs
  `/webhooks/telegram/customer`), and their BotFather names are Wrang Owner / Wrang Customer.
- **Telegram update lost after restart** — the per-chat FIFO/debounce queue is in memory;
  a restart drops pending updates and their `telegram_updates` dedupe row prevents immediate
  replay. Send the message again after the app is healthy.


## Data import — first wholesaler

Replace the seeded demo world with a real wholesaler's ledger from the owner bot.
Everything is deterministic (no LLM decides validity, amounts, dedupe, or file type).

### One-time setup

Add to `.env` (never commit):

```bash
CUSTOMER_BOT_USERNAME=wrang_customer_bot   # @BotFather username WITHOUT @
IMPORT_MAX_MB=10                           # upload size cap
IMPORT_TOKEN_TTL_DAYS=7                    # shop deep-link validity
IMPORT_DIR=./data/imports                  # gitignored; files auto-deleted after 30 days
```

Run migrations and (optionally) seed an empty business + owner for clean import testing:

```bash
uv run alembic upgrade head                 # applies 0010 (head)
uv run python -m scripts.seed --empty       # business + owner, zero shops/invoices
# or keep the 15-shop demo (all unlinked): uv run python -m scripts.seed
# link one explicit dev shop at seed time:
# uv run python -m scripts.seed --dev-shop-chat-id <chat_id> --dev-shop-name "Sharma Traders"
```

The owner Telegram id must be in `OWNER_TELEGRAM_IDS` (seeded into `owner_users`).
The customer bot still needs its webhook set (see Telegram webhook setup above).

### Owner flow (Telegram)

1. Download a template: send `/template` to the owner bot. It sends
   `https://<PUBLIC_BASE_URL>/dev/sample_ledger.xlsx` and
   `https://<PUBLIC_BASE_URL>/dev/sample_ledger.csv` (dev-only routes; also usable with:
   `curl -o sample_ledger.xlsx https://<tunnel>/dev/sample_ledger.xlsx`).
2. Upload an `.xlsx`, `.xls` (convert to `.xlsx` first) or `.csv` to the owner bot.
   The bot replies "File mila. Parse kar raha hoon..." then shows a preview card:
   valid rows, errors, existing shops, total outstanding, new shops, warnings (e.g.
   transactions missing a transaction ID), and buttons **[Confirm Import]**,
   **[Download errors CSV]**, **[Cancel]**.
3. If columns are ambiguous, reply `1` (Master/shops), `2` (Invoices), `3` (Payment
   history) or `4` (Full export).
4. Tap **Confirm Import**. Valid rows commit; invalid rows are skipped and stay listed
   with row numbers. Re-download errors using **Download errors CSV**.
5. Link each shop: send `/link Sharma Traders` (name or shop_id). The bot returns
   `https://t.me/<CUSTOMER_BOT_USERNAME>?start=link_<token>` plus "Shop ko ye link bhejo".
   The shop opens it in the customer bot; the shop is linked and the owner gets
   "Sharma Traders linked ✅".
6. Payment history (transactions): upload a Receipt/Payment/Paid/Received style export
   (or choose `3` for Payment history / `4` for Full export). Transaction preview shows
   `transactions: N valid, M issues, K shops affected`; on commit the reply includes
   `Scores updated for N shops: ...`. Duplicate rows are skipped on re-import. Preview
   warns when rows lack a transaction ID (`external_id` and `reference`).

### Credit score + owner commands

Credit score is deterministic (never LLM). `<5` credit transactions → score `NULL`,
label `New`. 5+ transactions use the last 12 credit transactions and the last 12 paid
invoices matched to a transaction (same shop, case-insensitive `invoice_no`):
`on_time_pct` / `avg_days_late` exclude unmatched/open/disputed invoices;
`payment_consistency = max(0, 1 - pstdev(days_late) / 14)`;
`dispute_rate = min(1, disputed / max(total, 1))` over the last 12 shop invoices.
Score 0–100 with label `Reliable` (≥80), `Okay` (50–79) or `Risky` (<50). Scores
recompute on transaction import commit, on Razorpay `payment.captured` webhooks (score
failure logs `score_recompute_failed` and never fails the webhook), and on `/addshop` or
`/link` if the shop already has transactions.

- `/score <shop>` — score card: label, score/100, weighted components, last 5
  transactions.
- `/score_override <shop> <label> <reason>` — owner override sets displayed label +
  reason + `overridden_at`/`overridden_by`; `credit_score` and `score_computed_at` do not
  change. Allowed labels (case-insensitive): `reliable`, `okay`, `risky`; invalid labels
  and shops from another business are rejected. Audited as `score_override`.
- `/score_reset <shop>` — clears override label/reason/`overridden_at`/`overridden_by`
  and restores the computed label. Audited as `score_reset`.
- Campaign plans rank label first (`Reliable`, `Okay`, `Risky`, then `New`), within
  non-New labels by `score * outstanding` descending then outstanding descending, and
  within `New` by outstanding descending. Candidates with outstanding above
  `credit_limit` get `risk_flag: "over_limit"`. Top-level `warnings` (over-limit shops +
  New-shop track-record note) are prepended to the owner reply outside the LLM. Draft
  preview includes each shop's credibility label.

Verify migration/rollback locally (does not touch data mutations beyond schema):

```bash
uv run alembic upgrade head
uv run alembic downgrade 0007
uv run alembic upgrade head
```

Quick add one shop: `/addshop Naya shop: Sharma Traders, 9876543210, sharma@x.com`
(or just send `Naya shop: Sharma Traders, 9876543210, sharma@x.com`).
Review past imports and re-preview: `/import` or `/import <import_id>`.
Dev shortcut (ENV=dev only): customer bot `/dev_link <shop name or id>` links the sender
directly without a token, useful for dry runs.

### Sample commands / verification

```bash
# Preview + commit a file without Telegram (creates a previewed import for the CLI)
uv run python -m app.services.ledger_import path/to/ledger.xlsx master
# After confirming in Telegram, verify counts
docker compose exec -T db psql -U wrang -d wrang -c "select count(*) from shops;"
docker compose exec -T db psql -U wrang -d wrang -c "select file_name,status,valid_count,error_count from imports order by created_at desc limit 5;"
docker compose exec -T db psql -U wrang -d wrang -c "select name,phone,whatsapp_number,email,external_id from shops order by created_at desc limit 5;"
```

Files are stored at `<IMPORT_DIR>/<business_id>/<import_id>_<filename>`; startup cleanup
deletes files older than 30 days while keeping the `imports` audit rows.

### Common import errors

- **"Ye file password-protected ho sakti hai ya purani .xls hai"** — remove the password
  in Excel and save as `.xlsx` or CSV; `.xls` is rejected with a convert message.
- **"File me invoices wali sheet/columns nahi mile"** — wrong sheet or header names.
  Check `docs/pilot/ledger-column-reference.md` or use `/template`.
- **"amount not a number" / "amount must be greater than 0"** — amounts may include `₹`
  and commas but must be numeric and > 0.
- **"phone invalid"** — phone must have 10 digits (auto `+91`) or 12 digits starting `91`;
  digits only after stripping separators.
- **"email invalid"** — missing `@` or whitespace.
- **"invalid due date"** — accepted: `DD-MM-YYYY`, `DD/MM/YYYY`, `YYYY-MM-DD`,
  `YYYY/MM/DD`, `DD-MM-YY`, Excel date cells/serials.
- **"dup invoice (pehle row N me)"** — same `(shop, invoice_no)` appears twice in one
  file; later row is rejected. Existing DB invoices are skipped, not duplicated.
- **"File 10 MB se badi hai"** — raise `IMPORT_MAX_MB` or split the file.
- **"Kya data hai? 1) Master..."** — type ambiguous; answer 1/2/3/4.
- **"Import preview nahi bana: ..."** — parse failed; the failed attempt is kept in
  `imports` with `status='failed'` and `error_message`.
- **Customer bot upload rejected** — ledger files only go to the owner bot.
- **"CUSTOMER_BOT_USERNAME configure nahi hai"** — set it in `.env`, restart the app.
- **Token expired/used** — links are single-use and expire after
  `IMPORT_TOKEN_TTL_DAYS`; run `/link <shop>` again for a fresh link.

## 1. One-time setup

1. Fill `.env` locally (never commit it):
   - `SARVAM_API_KEY`, `SARVAM_MODEL=sarvam-105b`.
   - `TELEGRAM_OWNER_BOT_TOKEN`, `TELEGRAM_CUSTOMER_BOT_TOKEN`,
     `TELEGRAM_WEBHOOK_SECRET` (random string).
   - `OWNER_TELEGRAM_IDS` (comma-separated numeric Telegram user ids).
   - `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`
     (test-mode keys; `RAZORPAY_TEST_MODE=true`).
   - `BUSINESS_ID`, `BUSINESS_NAME` (shown to shops instead of "Wrang").
2. `uv sync --all-groups`
3. `docker compose up -d db`
4. `uv run alembic upgrade head`
5. `uv run python -m scripts.seed`

Owner access is server-side: the Telegram user id must exist in `owner_users` for the
business (created by the seed from `OWNER_TELEGRAM_IDS`). The seeded owner receives the
daily summary; add more `owner_users` rows directly if needed (only role `owner` is
supported in the pilot; accountant is out of scope).

## 2. Running

- API + scheduler: `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000`
  (or `docker compose up --build`, which also starts Caddy on port 8080).
- The scheduler sends the daily summary at `DAILY_SUMMARY_HOUR_IST` (default 09:00
  IST) to all owners of `BUSINESS_ID`.
- `/health` returns JSON (`db`, `sarvam`, `razorpay_webhook_seen_last_hour`, `business_id`); see "Local Mac pilot" above.

## 3. Telegram webhooks

With a public HTTPS tunnel pointing at port 8000:

Owner bot:

```bash
curl -X POST "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<host>/webhooks/telegram/owner","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
```

Customer bot:

```bash
curl -X POST "https://api.telegram.org/bot$TELEGRAM_CUSTOMER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<host>/webhooks/telegram/customer","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
```

Both routes verify `X-Telegram-Bot-Api-Secret-Token` with constant-time compare, answer
callback queries, and process updates in a background task. Pending Telegram updates can
also be polled via `TelegramAdapter.poll_once` for local testing.

Shop chats are mapped by `shops.telegram_chat_id`. Seed leaves all shops `NULL`; link a
real shop via `/link <shop name>` from the owner bot (or pass `--dev-shop-chat-id` to seed
one explicit dev shop). Migration `0010` clears legacy `900000xxx` placeholders.

## 4. Razorpay test-mode webhook

Create a test-mode webhook in the Razorpay dashboard pointing at
`https://<host>/webhooks/razorpay` with `RAZORPAY_WEBHOOK_SECRET`. Events handled:

- `payment.captured`, `payment_link.paid`, `order.paid` — allocate by `notes.invoice_ids`
  and `notes.business_id`/`notes.shop_id`, falling back to `reference_id` (link id or
  invoice number).
  - Exact match → invoice `paid`.
  - Amount < outstanding → invoice `partial` + auto-created balance payment link.
  - Amount > outstanding → invoice `paid` + `unapplied` credit on the payment for owner
    follow-up.
  - No match → `unapplied_payment` queue (`allocate_payment`).
  - Never auto-closes an invoice on a mismatch.
- `payment.failed` — audited only.
- `refund.processed` — marks payment `reversed` and reopens the invoice.

Local smoke test without Razorpay: `POST /dev/simulate/razorpay` (404 when `ENV!=dev`),
or:

```bash
uv run python scripts/simulate_customer.py
```

## Razorpay test-mode verification

`POST /dev/simulate/razorpay` is simulation only, not live Razorpay verification. A human
with Razorpay test-mode keys and a public HTTPS tunnel must execute these steps and
attach the results to PR #1 before merge.

1. Start the app: `docker compose up`. Expose with `cloudflared tunnel --url http://localhost:8000` (or ngrok). Copy the public HTTPS URL.
2. Razorpay dashboard → Settings → Webhooks → Add endpoint: `https://<tunnel>/webhooks/razorpay`, set `RAZORPAY_WEBHOOK_SECRET` locally to a matching random string, subscribe to `payment.captured`, `payment.failed`, `payment_link.paid`, `refund.processed`, `order.paid`.
3. Create a payment link via the customer bot or `/dev/` helper for a small test amount (₹1).
4. Pay with Razorpay test UPI (success@razorpay) or test card `4111 1111 1111 1111`.
5. Verify:
   - `payment.captured` arrives, signature verified, event stored in `processed_webhook_events`
   - invoice moves to `captured` → `settled` in `payments` / `invoices` tables
   - audit_log has one entry per event
   - Trigger a refund from Razorpay dashboard → `refund.processed` arrives → invoice reopens
6. Replay the same `payment.captured` event (Razorpay dashboard has a "resend" option, or curl the webhook with the same payload and signature): confirm no duplicate processing.
7. Send a forged signature (curl with a wrong header): confirm HTTP 400 and no DB mutation.

## 5. Approval gate operations

- A draft creates a campaign in `pending_approval` with a 60-minute `expires_at`.
- Owner approves via inline buttons (`action:approve:<campaign_id>`) or by typing an
  approval word while exactly one campaign is pending. Typed approval with zero or
  multiple pending campaigns is refused.
- Double approval returns an idempotent reply; `send_campaign` refuses unapproved or
  expired campaigns. Expired campaigns must be re-drafted.
- Every tool call, owner/customer message, approval/rejection, webhook and escalation is
  written to `audit_log`. To verify zero unapproved sends:

```sql
select action, count(*) from audit_log
where action in ('tool.send_campaign','campaign.send_rejected','campaign.approved')
group by action;
```

There should be no `tool.send_campaign` row for a campaign without a prior
`campaign.approved` row. Unapproved attempts appear as `campaign.send_rejected` with a
reason.

## 6. Disputes and claims

- Shop says "paid" → P2 classifies `paid_claimed` → `record_payment_claim` creates an
  `open` claim (invoice remains unsettled) → shop gets a neutral "will verify" reply.
  Owner sees them in `get_unverified_claims`. A later captured webhook marks matching
  open claims `matched`.
- Shop disputes an invoice/amount → invoice is marked `disputed`, the shop's
  `collection_paused` flag is set (excluded from `plan_collection_campaign` and rejected
  by `draft_campaign`), and an escalation message goes to the owner. Clear the pause
  manually after resolving: `update shops set collection_paused=false where id='...'`.
- Abusive replies escalate to the owner and mark the campaign target `disputed`.

## 7. Common failures

- **"data load nahi hua" from the owner assistant** — a tool returned `ok=false` or
  Sarvam failed. Check API logs, `audit_log`, and verify `DATABASE_URL` / MCP subprocess
  can import from the repo root (`PYTHONPATH` is set by `MCPClient`).
- **Signature failures on `/webhooks/razorpay`** — ensure the webhook secret matches and
  a proxy is not rewriting the raw body.
- **Telegram 401/403** — token wrong or bot not started by the user; Telegram requires
  the user to `/start` the bot first.
- **Campaign says `telegram_not_linked` / "not linked to Telegram"** — the shop has
  `telegram_chat_id` NULL or a placeholder (`900000xxx` or `< 1000000000`). Run
  `uv run alembic upgrade head` (applies `0010` cleanup), generate a fresh link with
  `/link <shop name>` in the owner bot, and have the shop open it in the customer bot.
  Check linked status:
  `select name, telegram_chat_id from shops order by name;` — real linked ids are
  `>= 1000000000` and must not be the owner's Telegram id.
- **Duplicate webhook** — expected; `processed_webhook_events` has UNIQUE
  `header_event_id` (from `x-razorpay-event-id`), composite PK `(event_id, payment_id)`,
  and a duplicate `razorpay_payment_id` guard.
- **JSON drift from the LLM** — two malformed P1 responses in a row trigger the
  temperature-0 P5 router. All raw/parsed LLM I/O is stored in `interactions.meta_json`
  for debugging.
- **Rollback** — `alembic downgrade -1` reverts the latest schema migration; migration
  `0010` is a one-way data cleanup that nulls placeholder shop chat ids and has an
  intentional no-op downgrade. Keep `.env` and the Postgres volume backed up locally.

## Backup & restore

Backups use `pg_dump` from the Compose Postgres service (`db`/`wrang`/`wrang`; override
with `POSTGRES_SERVICE`, `POSTGRES_USER`, `POSTGRES_DB` if your compose differs). Both
scripts load `.env` from the repo root and must be run from the repo root.

```bash
scripts/backup.sh
```

Writes `~/wrang-backups/wrang-YYYYMMDD-HHMMSS.sql.gz` (`BACKUP_DIR` and
`BACKUP_RETAIN_DAYS` respected).

The script fails if `pg_dump` errors or the gzipped file is under 1 KB, and deletes
`wrang-*.sql.gz` files older than `BACKUP_RETAIN_DAYS` (default 7).

Restore (interactive confirmation prompts for the DB name; `--yes` is required when
stdin is not a TTY):

Interactive confirmation:

```bash
scripts/restore.sh ~/wrang-backups/wrang-20261217-060000.sql.gz --target-db wrang
```

Non-interactive (`--yes`):

```bash
scripts/restore.sh ~/wrang-backups/wrang-20261217-060000.sql.gz --target-db wrang --yes
```

The restore script terminates connections to the target DB, drops and recreates it,
then loads the gzip. `--target-db DBNAME` selects the destination database (default
`wrang`); the target DB is dropped/recreated before restore, so point it at the intended
database. Verify after restore:

```bash
docker compose exec -T app uv run alembic current
docker compose exec -T db psql -U wrang -d wrang -c "select count(*) from invoices;"
```

Schedule daily backups with launchd (rendered by `scripts/install_launchd.sh`, default
06:00; see "Process supervision (launchd)" below).

## Process supervision (launchd)

`scripts/launchd/com.wrang.pilot.plist.template` runs `caffeinate -dims docker compose up`
plus `cloudflared tunnel run <tunnel>` with `RunAtLoad` and `KeepAlive` (logs to
`/tmp/wrang-pilot.log` and `/tmp/wrang-pilot.err`). `com.wrang.backup.plist.template`
runs `scripts/backup.sh` daily at `BACKUP_HOUR` (logs to `/tmp/wrang-backup.log` and
`/tmp/wrang-backup.err`).

Install (checks macOS, `cloudflared`, `docker`, `uv`; prompts for repo path, tunnel name
and backup hour, then loads both agents into `~/Library/LaunchAgents`):

Named tunnel:

```bash
scripts/install_launchd.sh
```

Quick Tunnel (no named tunnel; skips cloudflared and prints the manual command):

```bash
scripts/install_launchd.sh --quick-tunnel
```

Verify both agents are loaded:

```bash
launchctl list | grep wrang
```

Troubleshooting: if `launchctl bootstrap` says "already loaded", run
`launchctl bootout gui/$(id -u)/com.wrang.pilot` (and `com.wrang.backup`) and retry; if it
reports "bad ownership", `chmod 644` the plist in `~/Library/LaunchAgents/`. Inspect logs
with `tail -f /tmp/wrang-pilot.log /tmp/wrang-pilot.err`. Remove both agents with:

```bash
scripts/uninstall_launchd.sh
```
