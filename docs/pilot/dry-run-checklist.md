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
