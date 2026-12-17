# Runbook — Telegram collections pilot

## Local Mac pilot

Pilot runs on a single MacBook: Docker Compose (app + Postgres + Caddy) on port 8000,
exposed through a Cloudflare named tunnel. Everything below is copy-pasteable; replace
`wrang.<yourdomain>` with your hostname.

### Prerequisites

- macOS 13+.
- Docker Desktop with at least 4 GB RAM allocated (Settings → Resources).
- `cloudflared` and `uv` installed (`brew install cloudflared uv`).
- A domain added to Cloudflare (needed for the named tunnel).

### One-time setup

```bash
brew install cloudflared uv
cloudflared tunnel login
cloudflared tunnel create wrang-pilot
cloudflared tunnel route dns wrang-pilot wrang.<yourdomain>

# write ~/.cloudflared/config.yml
cat > ~/.cloudflared/config.yml <<'YAML'
tunnel: wrang-pilot
credentials-file: /Users/<your-user>/.cloudflared/<tunnel-uuid>.json
ingress:
  - hostname: wrang.<yourdomain>
    service: http://localhost:8000
  - service: http_status:404
YAML
```

Replace `<tunnel-uuid>.json` with the file printed by `cloudflared tunnel create
wrang-pilot` (in `~/.cloudflared/`). Do not automate `cloudflared tunnel login` or DNS —
both need your Cloudflare login.

### First run

```bash
cp .env.example .env
# edit .env — required values and where they come from:
#   SARVAM_API_KEY             https://dashboard.sarvam.ai → API keys
#   TELEGRAM_OWNER_BOT_TOKEN   @BotFather on Telegram → /newbot (owner bot)
#   TELEGRAM_CUSTOMER_BOT_TOKEN @BotFather → /newbot (customer/shop bot)
#   TELEGRAM_WEBHOOK_SECRET    any random string (also passed to setWebhook)
#   OWNER_TELEGRAM_IDS         numeric Telegram user id from @userinfobot
#   RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET  Razorpay dashboard → API keys (test mode)
#   RAZORPAY_WEBHOOK_SECRET    Razorpay dashboard → Webhooks (same value there)
#   BUSINESS_ID / BUSINESS_NAME your business; RAZORPAY_TEST_MODE=true
#   METRICS_BASIC_AUTH         optional user:pass protecting /metrics
#   SENTRY_DSN                 optional Sentry project DSN
uv sync --all-groups
docker compose up -d --build
uv run alembic upgrade head
uv run python -m scripts.seed
cloudflared tunnel run wrang-pilot   # quick manual check; Ctrl+C after confirming
scripts/install_launchd.sh
```

`install_launchd.sh` runs `docker compose up` + `cloudflared tunnel run` under launchd
with `caffeinate -dims`, and schedules the daily backup. Stop any manual `cloudflared`
process before loading it.

### Razorpay webhook setup

In Razorpay dashboard → Settings → Webhooks → Add endpoint:

- URL: `https://wrang.<yourdomain>/webhooks/razorpay`
- Secret: same random string as `RAZORPAY_WEBHOOK_SECRET` in `.env`
- Events: `payment.captured`, `payment.failed`, `payment_link.paid`, `order.paid`,
  `refund.processed`

Test from the dashboard: create a ₹1 payment link in test mode, pay with
`success@razorpay`, then open the webhook entry and use **Resend** to replay the event
(duplicates must be ignored). Failures and response codes appear in Razorpay dashboard →
Webhooks → the endpoint's event log, and locally in `/tmp/wrang-pilot.log`,
`/tmp/wrang-pilot.err`, and the `audit_log` table.

### Telegram webhook setup

The app uses webhook mode with fixed routes (the bot token is **not** in the URL path):

```bash
# Owner bot
curl -X POST "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://wrang.<yourdomain>/webhooks/telegram/owner","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
# Customer bot
curl -X POST "https://api.telegram.org/bot$TELEGRAM_CUSTOMER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://wrang.<yourdomain>/webhooks/telegram/customer","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
# Check
curl -s "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/getWebhookInfo"
```

Each bot needs the human to open it and tap `/start` once before Telegram delivers
messages. Map shop chats by updating `shops.telegram_chat_id` from placeholder seed ids.

### Daily health check

Run every morning (five commands):

```bash
launchctl list | grep wrang
curl -s https://wrang.<yourdomain>/health | jq
# Razorpay dashboard → Webhooks → check for failed deliveries in the last 24h
ls -lt ~/wrang-backups | head -3
docker compose ps
```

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
  backup if needed, and point the same named `wrang-pilot` cloudflared tunnel at the VPS
  (`cloudflared tunnel run wrang-pilot` with the same credentials).

### Recovery playbook

- **Webhook down / payments not updating**: check the tunnel with
  `cloudflared tunnel info wrang-pilot` and the app with
  `docker compose logs app --tail 100`; fix the tunnel/app, then re-send the missed event
  from the Razorpay dashboard (Webhooks → event → Resend).
- **DB corrupted / bad data**: stop writes (`docker compose stop app`), restore with
  `scripts/restore.sh ~/wrang-backups/<file>.sql.gz --target-db wrang`, then confirm with
  `docker compose exec -T app uv run alembic current` and `docker compose start app`.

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

```bash
# Owner bot
curl -X POST "https://api.telegram.org/bot$TELEGRAM_OWNER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<host>/webhooks/telegram/owner","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
# Customer bot
curl -X POST "https://api.telegram.org/bot$TELEGRAM_CUSTOMER_BOT_TOKEN/setWebhook" \
  -H 'content-type: application/json' \
  -d '{"url":"https://<host>/webhooks/telegram/customer","secret_token":"<TELEGRAM_WEBHOOK_SECRET>"}'
```

Both routes verify `X-Telegram-Bot-Api-Secret-Token` with constant-time compare, answer
callback queries, and process updates in a background task. Pending Telegram updates can
also be polled via `TelegramAdapter.poll_once` for local testing.

Shop chats are mapped by `shops.telegram_chat_id` (the seed uses placeholder ids
`900000001..900000015`; replace them with the shop contact's real Telegram chat id
before a pilot conversation).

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
- **Duplicate webhook** — expected; `processed_webhook_events` has UNIQUE
  `header_event_id` (from `x-razorpay-event-id`), composite PK `(event_id, payment_id)`,
  and a duplicate `razorpay_payment_id` guard.
- **JSON drift from the LLM** — two malformed P1 responses in a row trigger the
  temperature-0 P5 router. All raw/parsed LLM I/O is stored in `interactions.meta_json`
  for debugging.
- **Rollback** — `alembic downgrade -1` reverts the latest migration; the pilot has no
  destructive data migrations. Keep `.env` and the Postgres volume backed up locally.

## Backup & restore

Backups use `pg_dump` from the Compose Postgres service (`db`/`wrang`/`wrang`; override
with `POSTGRES_SERVICE`, `POSTGRES_USER`, `POSTGRES_DB` if your compose differs). Both
scripts load `.env` from the repo root and must be run from the repo root.

```bash
scripts/backup.sh
# writes ~/wrang-backups/wrang-YYYYMMDD-HHMMSS.sql.gz (BACKUP_DIR / BACKUP_RETAIN_DAYS respected)
```

The script fails if `pg_dump` errors or the gzipped file is under 1 KB, and deletes
`wrang-*.sql.gz` files older than `BACKUP_RETAIN_DAYS` (default 7).

Restore (interactive confirmation prompts for the DB name; `--yes` is required when
stdin is not a TTY):

```bash
scripts/restore.sh ~/wrang-backups/wrang-20261217-060000.sql.gz --target-db wrang
# or:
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

```bash
scripts/install_launchd.sh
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
