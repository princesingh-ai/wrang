# Wrang Local Mac Pilot — Dry-Run Checklist

Complete every item **before** onboarding the first wholesaler. Machine-specific items
(tunnel, Razorpay/Telegram/Sentry credentials) are for the human to verify on the Mac.

- [ ] `docker compose up -d` — all containers healthy (`docker compose ps`)
- [ ] `uv run alembic upgrade head` — no errors
- [ ] `uv run python -m scripts.seed` (same as running `scripts/seed.py`; `-m` keeps `app` importable) — 15 shops, 50 invoices seeded
- [ ] `launchctl list | grep wrang` shows both plists (`com.wrang.pilot`, `com.wrang.backup`)
- [ ] `curl -s https://wrang.<yourdomain>/health | jq` → `db:"ok"`, `sarvam:"ok"` (send one bot message first if Sarvam was never called, then retry within 5 min)
- [ ] Telegram: owner bot `/start` → "kaun pending hai" returns real buckets
- [ ] Telegram: customer bot from second account `/start` works
- [ ] Razorpay test-mode: create ₹1 payment link → pay with `success@razorpay` → webhook captured → invoice settled in DB → visible in owner console
- [ ] Razorpay: replay the same event from dashboard → no duplicate in `processed_webhook_events`
- [ ] Razorpay: forged signature curl → 400, no DB mutation
- [ ] `scripts/backup.sh` runs, file appears in `~/wrang-backups/`
- [ ] `scripts/restore.sh` into a scratch DB → `alembic current` matches prod → count rows in `invoices` matches
- [ ] Sentry test: trigger a synthetic exception (`/dev/sentry-test` equivalent: unit test or `sentry_sdk.capture_exception`, with `SENTRY_DSN` set) → appears in Sentry project
- [ ] Mac sleep test: run `caffeinate -dims`, close the lid, wait 1 minute, reopen → `curl /health` still 200 after 30s
- [ ] First owner "2 lakh urgent" flow end-to-end with seeded data → draft → approve → sent → simulate capture → status updated
