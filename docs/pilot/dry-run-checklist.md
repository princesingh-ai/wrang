# Wrang Local Mac Pilot — Dry-Run Checklist

Complete every item **before** onboarding the first wholesaler. Machine-specific items
(tunnel, Razorpay/Telegram/Sentry credentials) are for the human to verify on the Mac.

- [ ] `docker compose up -d` — all containers healthy (`docker compose ps`); `db` listens on host port **5433** (`0.0.0.0:5433->5432/tcp`), not 5432
- [ ] `cloudflared tunnel --url http://localhost:8000` running; copy the printed `https://<random>.trycloudflare.com` URL (it rotates on every restart)
- [ ] `uv run alembic upgrade head` — no errors
- [ ] `uv run python -m scripts.seed` (same as running `scripts/seed.py`; `-m` keeps `app` importable) — 15 shops, 50 invoices seeded
- [ ] `uv run python scripts/doctor.py` — host DB (localhost:5433) connects and `/health` reports `db:"ok"`
- [ ] `docker compose exec -T db psql -U wrang -d wrang -c "select count(*) from shops; select count(*) from invoices;"` → 15, 50 (host port is 5433; host-side psql: `psql -h localhost -p 5433 -U wrang -d wrang`)
- [ ] `launchctl list | grep wrang` shows both plists (`com.wrang.pilot`, `com.wrang.backup`)
- [ ] `curl -s https://<quick-tunnel-url>/health | jq` → `db:"ok"`, `sarvam:"ok"` (paste the current Quick Tunnel URL; send one bot message first if Sarvam was never called, then retry within 5 min)
- [ ] Telegram webhook: both `setWebhook` curls use the current Quick Tunnel URL in place of `wrang.<yourdomain>` (re-run after every `cloudflared` restart)
- [ ] Telegram: owner bot `/start` → "kaun pending hai" returns real buckets
- [ ] Telegram: customer bot from second account `/start` works
- [ ] Razorpay webhook: endpoint URL updated to the current Quick Tunnel URL in place of `wrang.<yourdomain>`
- [ ] Razorpay test-mode: create ₹1 payment link → pay with `success@razorpay` → webhook captured → invoice settled in DB → visible in owner console
- [ ] Razorpay: replay the same event from dashboard → no duplicate in `processed_webhook_events`
- [ ] Razorpay: forged signature curl → 400, no DB mutation
- [ ] `scripts/backup.sh` runs, file appears in `~/wrang-backups/`
- [ ] `scripts/restore.sh` into a scratch DB → `alembic current` matches prod → count rows in `invoices` matches
- [ ] Sentry test: trigger a synthetic exception (`/dev/sentry-test` equivalent: unit test or `sentry_sdk.capture_exception`, with `SENTRY_DSN` set) → appears in Sentry project
- [ ] Mac sleep test: run `caffeinate -dims`, close the lid, wait 1 minute, reopen → `curl /health` still 200 after 30s
- [ ] First owner "2 lakh urgent" flow end-to-end with seeded data → draft → approve → sent → simulate capture → status updated

### Data import + deep-link dry run

- [ ] `uv run python -m scripts.seed --empty` (or keep seeded data) and `CUSTOMER_BOT_USERNAME` set in `.env`; app restarted
- [ ] Owner bot `/template` sends `sample_ledger.xlsx` and `sample_ledger.csv`
- [ ] Upload `sample_ledger.xlsx` to owner bot → progress message → preview card shows valid/issue counts, new shops, outstanding and 3 buttons
- [ ] Preview does not change shop count; `imports.status='previewed'`; file stored under `data/imports/<business_id>/<import_id>_<filename>`
- [ ] **Confirm Import** → summary shows imported shops/invoices; `select count(*) from shops` increases
- [ ] Bad row file (bad phone/amount/dup invoice) → preview lists row errors; errors CSV downloads; valid rows still commit
- [ ] Cancel button marks import `cancelled`; failed parse keeps `imports` row with `status='failed'` and `error_message`
- [ ] `/addshop Naya shop: Test Shop, 9876543210, test@x.com` creates shop with `+919876543210`; invalid phone rejected
- [ ] `/import` lists recent imports and re-preview works
- [ ] Owner `/link <shop name>` returns `https://t.me/<customer_bot>?start=link_<token>`; `get_shop_link` tool returns url + expires_at
- [ ] Open link in customer account → "… ke naam se linked ho gaya ✅", `shops.telegram_chat_id` updated, owner gets "… linked ✅"
- [ ] Reuse same link → friendly used-token error; expired token → friendly expiry error
- [ ] Customer `/start` when linked → "Namaste <shop> ji"; unknown sender `/start` → polite unknown-shop message
- [ ] Customer bot document upload → rejected politely; oversized (>10 MB) owner upload → rejected with audit row
- [ ] `/dev_link <shop>` works only when `ENV=dev`; `/dev/sample_ledger.*` return 404 outside dev
