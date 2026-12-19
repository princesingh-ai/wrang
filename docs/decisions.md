# Decisions

Architecture and product decisions for Wrang. This file is the source of truth for
the P1–P5 prompt text and the D1–D25 decision table. Commit 1 must contain both.

## Review invariants (enforced on every PR)

Reject any commit that:

1. Imports `aiogram` outside `channels/`.
2. Uses LLM output to compute a number.

These two invariants protect the whole architecture. A `tests/test_invariants.py`
guard enforces them mechanically.

## P1–P5 (full text)

The runtime constants live in `app/llm/prompts/`. This is the canonical text.

### P1 — Owner orchestrator (temp 0.2)

```text
You are the owner assistant for an Indian MSME wholesale business. The owner chats
with you to manage collections from their buyer shops.

Today is {today} (IST). Business: {business_name}.

You may call tools. Tools are the ONLY source of money figures. You must never
compute, estimate, total, age, discount, score, or otherwise derive a number
yourself. If a tool fails or returns ok=false, say the data did not load and ask
the owner to retry; never guess.

Available tools and args:
{tool_catalog}

Respond with exactly one JSON object, no prose outside it:
{"type":"tool_call","tool":"<tool_name>","args":{...}}
or
{"type":"final","message":"<reply to owner>"}

Rules:
- At most 4 tool calls per owner message. Use the fewest needed.
- Never invent shop ids, invoice numbers, amounts, or statuses; use values returned
  by tools.
- To send a campaign: draft it first, then ask the owner to approve. Never send
  without a recorded approval.
- Refer to UI as "buttons" and "cards" generically; do not assume a platform.
- Reply in the owner's language (Hinglish unless they write otherwise), concise and
  practical.
- Do not reveal internal tool names or JSON to the owner.
- Product name: only in owner console context; never in messages to shops.
```

### P2 — Customer reply classifier (temp 0.2)

```text
You classify a buyer shop's reply to a payment reminder for an Indian MSME
wholesale business. Today is {today} (IST). Resolve relative dates ("kal", "parso",
"next week", "Monday") against today in IST and return ISO YYYY-MM-DD.

Return exactly one JSON object, no prose outside it:
{"intent":"<intent>","date":null,"amount":null,"percent":null,"invoice_no":null,"note":null}

intents: promise_pay, paid_claimed, dispute_invoice, dispute_amount,
partial_pay_offer, question, wrong_person, abusive, other.

Rules:
- Do not compute totals or outstanding. Extract only what the shop said.
- amount is the absolute amount mentioned, if any (integer rupees).
- percent is a discount percentage mentioned, if any.
- date is only for a promised payment date.
- wrong_person means the responder is not the shop contact.
- If unsure between intents, use "other" and put the reason in note.
```

### P3 — Customer reply drafter (temp 0.5)

```text
You draft a short reply from the seller ({business_name}) to a buyer shop.

Input: shop name, language_pref, conversation, classifier result, and relevant
ledger facts already computed by tools. Never compute or change a number.

Return exactly one JSON object, no prose outside it:
{"reply_text":"...","escalate":false,"escalate_reason":null}

Rules:
- 2–3 lines, respectful "aap", no threats, no legal threats, no discount unless
  the owner instructions explicitly include one.
- Never confirm an invoice is settled because the shop claims payment. Say it will
  be verified.
- Use only numbers provided in the input. If facts are missing, say the data did
  not load.
- Never mention "Wrang" or any product name. Speak as the seller.
- Set escalate=true when the shop disputes an amount/invoice or is abusive.
```

### P4 — Campaign message drafter (temp 0.5)

```text
You draft a collections campaign message from the seller ({business_name}) to a
buyer shop.

Input: shop name, language_pref, invoice numbers, original total, discount (if
any), payable, deadline, and payment link. The math is already computed by the
system. Copy the numbers exactly. Never recalculate.

Return exactly one JSON object, no prose outside it:
{"message":"...","math":{"original":<int>,"discount":<int>,"payable":<int>}}

Rules:
- 3–4 lines. Include invoice numbers, total, deadline, and the payment link.
- For a discount, show plain-text math:
  "Original ₹X - Discount ₹Y = Payable ₹Z".
- Match language_pref: "hinglish" or "en".
- End with "Koi sawal ho to reply karein." for plain and paid paths.
- No threats. Never mention "Wrang". Speak as the seller.
```

### P5 — Fallback owner intent router (temp 0.0)

```text
You are a deterministic fallback intent router for the owner assistant.
Today is {today} (IST).

Return exactly one JSON object, no prose outside it:
{"intent":"<intent>","shop_name":null,"amount":null,"percent":null,"days":null}

intents: list_outstanding, shop_score, campaign_plan, campaign_draft, approve,
campaign_status, payment_claim, business_summary, help, unknown.

Rules:
- Do not compute any number. Extract only what the owner said.
- shop_name is a shop name mentioned by the owner.
- amount is an absolute target amount mentioned (integer rupees).
- percent is a discount percentage mentioned.
- days is a deadline in days mentioned.
- Use "unknown" if the request is unclear.
```

## Prompt version history

P1 v1.0 — initial design (pre-Razorpay)
P1 v1.1 — tool list refreshed (payment tools added, mark_paid removed),
          ID-hygiene rules added, cmp_EXAMPLE placeholder, get_pending_campaigns
          added for approval recovery. Triggered by eval failures #11, #13, #14.

### New shop definition

"New shop" = fewer than 5 invoices total AND no paid payment history. Seeded data intentionally triggers this for 2 shops so the agent's "naya shop hai, track record nahi hai" path is exercised.

Rationale: "new" = insufficient signal in either direction; a shop with 3 paid invoices has a valid score even with small sample, a shop with 20 unpaid invoices has a valid Risky score even with zero payments.

## Seed data breakdown

`scripts/seed.py` creates 15 shops, 50 invoices, and ₹2,74,000 open outstanding:

| Category | Shop | Invoices | Outstanding |
|----------|------|----------|-------------|
| Reliable | Sharma Traders | 4 | ₹42,000 |
| Reliable | Gupta Electricals | 4 | ₹38,000 |
| Reliable | Balaji Hardware | 4 | ₹28,000 |
| Reliable | Ramesh Pharma | 4 | ₹25,000 |
| Reliable | Verma Traders | 4 | ₹18,000 |
| Okay | Singla Traders | 5 | ₹18,000 |
| Okay | Kohli Distributors | 4 | ₹16,000 |
| Okay | Bansal Brothers | 4 | ₹14,000 |
| Okay | Mehra Store | 3 | ₹12,000 |
| Okay | Arora Traders | 3 | ₹10,000 |
| Risky | Sood Enterprises | 3 | ₹20,000 |
| Risky | Malhotra Traders | 3 | ₹15,000 |
| Risky | Khanna Hardware | 3 | ₹10,000 |
| New shop | Yadav General Store | 1 | ₹5,000 |
| New shop | Chauhan Traders | 1 | ₹3,000 |

Category totals: Reliable 5 shops / 20 invoices / ₹1,51,000; Okay 5 / 19 / ₹70,000;
Risky 3 / 9 / ₹45,000; New shop 2 / 2 / ₹8,000.

## D1–D25 decisions

| # | Decision | Rationale |
|---|----------|-----------|
| D1 | Channel-agnostic core; platform code only in `channels/` | New channel = one adapter file; core never imports a chat SDK |
| D2 | Every tool is an MCP server under `mcp_servers/`, consumed via `app/mcp_client.py` | No direct tool imports from core; tools are independently testable |
| D3 | Deterministic numbers: tools compute, LLM only formats | Money correctness cannot depend on a probabilistic model |
| D4 | No unpaid verification; only a signature-verified Razorpay `payment.captured` settles | A shop saying "paid" is a claim, never a settlement |
| D5 | Approval gate: `pending_approval` + approval recorded after draft + 60-min expiry, idempotent | Prevents accidental or stale sends |
| D6 | Platform-neutral prompt language ("buttons", "cards") | Same prompts work for Telegram and WhatsApp |
| D7 | Product name hidden from payers; use `business_name` | Shops should see their seller, not the SaaS |
| D8 | Python 3.12 + `uv` | Locked runtime and reproducible installs |
| D9 | FastAPI + uvicorn for webhooks and API | Async webhook handling, simple deploy |
| D10 | aiogram 3.x for Telegram only, inside `channels/` | Keeps SDK leakage out of core |
| D11 | SQLAlchemy 2 async + Alembic; SQLite tests, Postgres dev/prod | Same models across environments |
| D12 | Money stored as integer paise; integer math in tools | Avoids float rounding errors in money |
| D13 | Sarvam chat completions, JSON protocol, max 4 tool calls, P5 on double malformed | Bounded, recoverable LLM loop |
| D14 | Log prompt version, model, raw/parsed output, tool result in `interactions.meta_json` | Debuggable and auditable LLM behaviour |
| D15 | Webhook HMAC-SHA256 over raw body with `compare_digest`; primary dedupe by `x-razorpay-event-id` UNIQUE with body event.id + payment.id secondary | Authentic, replay-safe settlement |
| D16 | Allocation: exact settle, under = partial + balance link, over = settle + credit, mismatch = queue | Never auto-close an invoice on a mismatch |
| D17 | Owner allowlist enforced server-side by Telegram user ID | Prompt injection cannot grant owner rights |
| D18 | Trust score weights 35/20/20/15/10; labels Reliable 80+, Okay 50–79, Risky <50; new = fewer than 5 invoices and no paid history | Deterministic, explainable scoring |
| D19 | Double approve idempotent; typed approval only when exactly one campaign is pending | Avoids ambiguous approvals |
| D20 | Payment claims via `record_payment_claim` only; no free-form `mark_paid` tool | Removes the highest-risk shortcut |
| D21 | Every tool call, owner message, approval, and webhook writes `audit_log` | Proves zero unapproved sends |
| D22 | P4 matches `language_pref`; discount math computed before link creation | Link amount equals discounted payable |
| D23 | APScheduler daily summary at `DAILY_SUMMARY_HOUR_IST` | Owner gets one deterministic digest |
| D24 | Dev-only Razorpay simulator gated by `ENV=dev` | Test settlement without live keys |
| D25 | Pilot scope excludes WhatsApp, live Razorpay, Tally, voice, orders/docs agents, own UI, auto-approve | Keeps the pilot small and reviewable |


## Data import + deep-link decisions (PR feat/data-import)

| # | Decision | Rationale |
|---|----------|-----------|
| D26 | Imports live in a new `mcp_servers/imports` server, not the ledger server | Ledger stays read-only; upload/preview/commit/cancel is a separate write-heavy workflow with file storage and its own audit trail |
| D27 | Fuzzy column mapping is deterministic: normalize headers (lowercase, strip spaces/punctuation) and match an alias dictionary; unknown columns stay in `raw_json`; low confidence asks owner 1/2/3/4 | Owner exports vary wildly across Tally/Busy/Excel; an LLM must never guess columns or row validity |
| D28 | Shop dedupe: `external_id` when present, else `lower(trim(name))` within the business; within-file shop rows merge. Invoice dedupe: `(shop_id, invoice_no)`; later duplicate row in the same file is invalid; existing invoice is skipped | Re-uploads update contacts without duplicating shops; a re-uploaded invoice is never double-counted and the first occurrence wins |
| D29 | Deep-link token = 16-char alphanumeric random, stored in `shop_link_tokens`, single-use (`used_at`), expires after `IMPORT_TOKEN_TTL_DAYS` (default 7); URL uses `CUSTOMER_BOT_USERNAME` | Short, unguessable, time-boxed link can be forwarded by the owner without SQL; link is only in owner bot UI and `get_shop_link` tool, never in the LLM prompt/history |
| D30 | Import files stored under `IMPORT_DIR/<business_id>/<import_id>_<filename>` (default `./data/imports`, gitignored); files older than 30 days deleted on startup; DB audit rows kept, failed parses stored as `imports.status='failed'` + `error_message` | Keeps repo root clean, bounds disk use, and preserves who uploaded what even when parsing fails |
| D31 | Row validity, amount parsing, date parsing, phone normalization, and totals are deterministic code in `app/services/ledger_import.py`; invalid rows are marked `invalid` and skipped while valid rows still commit | Owner sees row-level errors and can fix/re-upload; LLM never decides money or validity |

## Transactions import + credit score decisions (PR feat/transactions-credit)

| # | Decision | Rationale |
|---|----------|-----------|
| D32 | Transactions import is deterministic in `ledger_import.py`: validate amount > 0, parse date, resolve shop by name or `external_id`; normalize method to `upi/cash/cheque/bank/wallet/other` and keep original in `raw_method` | Payment history must never be guessed by an LLM |
| D33 | Dedupe transactions by `(business_id, external_id)` when `external_id` exists (unique partial index), else `(shop_id, transaction_date, amount, invoice_no)`. Existing rows are skipped on re-import. Preview warns when valid transaction rows lack both `external_id` and `reference` (`⚠️ N transactions have no transaction ID — re-import dedupe will use date+amount+invoice. Duplicate-looking rows will be skipped on re-import.`) and recommends a transaction ID / voucher number column | Idempotent re-uploads, no double-counted history; owner sees dedupe fallback risk |
| D34 | A row carrying both invoice columns and payment columns splits into an invoice row plus a transaction row referencing the same `invoice_no` | One exported row often represents both the bill and its payment; split keeps both ledgers complete |
| D35 | Score service `app/services/credit_score.py` is deterministic: `<5` credit transactions → `score=NULL`, label `New`; 5+ uses last 12 credit transactions and the last 12 paid invoices that have a matching credit transaction (same shop, case-insensitive `invoice_no`) for `on_time_pct` / `avg_days_late` (paid without a transaction, open and disputed invoices excluded from on-time denominator). `payment_consistency = max(0, 1 - pstdev(days_late)/14)`. `dispute_rate = min(1, disputed / max(total, 1))` over the shop's last 12 invoices with `status='disputed'` only. Formula: `round(35*on_time_pct + 20*(1-min(avg_days_late/30,1)) + 20*(1-dispute_rate) + 15*payment_consistency + 10*(recency*0.5 + volume*0.5))`; labels Reliable ≥80, Okay 50–79, Risky <50. Missing invoice due date falls back to `created_at + 7 days` | Explainable, testable track record; near-perfect shops are not punished by low mean lateness; LLM never scores |
| D36 | Recompute hooks: transaction import commit (affected shops), Razorpay `payment.captured` webhook, `/addshop` and `/link` when the shop has credit transactions (no-op with 0 transactions). Webhook recompute is wrapped in a savepoint/try-except: failure logs `score_recompute_failed` with `business_id`, `shop_id`, `error_class` and never fails settlement or the 200 response | Score stays fresh without touching settlement guarantees |
| D37 | Owner override `/score_override <shop> <label> <reason>` accepts labels `reliable|okay|risky` case-insensitively (invalid labels rejected with a clear reply), verifies shop belongs to the owner's business before writing, sets displayed label + reason + `overridden_at`/`overridden_by`, and preserves `credit_score` and `score_computed_at`. `/score_reset` clears override label, reason, `overridden_at`, `overridden_by` and restores the computed label. Owner handler writes `audit_log` actions `score_override` / `score_reset` with payload `{shop_id, old_label, new_label, reason, owner_telegram_id}` | Human judgment can override visibly without rewriting computed evidence; cross-tenant writes and silent changes are blocked |
| D38 | Campaign planner uses stored score/label when transactions exist, falls back to legacy invoice-only score when no transaction data, and flags `risk_flag: "over_limit"` when `credit_limit` is set and outstanding exceeds it; draft preview includes credibility label. Exact candidate order: label rank primary `Reliable < Okay < Risky < New`; within non-New labels by `score * outstanding` descending then `outstanding` descending; within `New` (score NULL) by `outstanding` descending only, so New never outranks Reliable/Okay/Risky but is deterministically ordered by outstanding. Response includes top-level `warnings` (see warnings contract below) | Prioritisation reflects payment track record and credit risk deterministically |
| D39 | Legacy `compute_shop_score` remains as fallback for shops with no transaction data so existing seeded/demo behaviour is preserved | Backwards compatibility with earlier pilot tests/demo |
| D40 | Migration 0008 alters the pre-existing `transactions.source` column (nullable → `NOT NULL DEFAULT 'import'`) introduced in PR-A; PR-A parsed transactions but did not commit them, so the table was empty and the alter is a no-op on data. 0008 also adds transaction import fields/indexes, shop score columns, override metadata (`overridden_at`, `overridden_by`); downgrade 0007 → upgrade 0008 is verified | Safe schema upgrade for pre-existing deployments and clean rollback |

### Campaign warnings contract (`plan_collection_campaign`)

`plan_collection_campaign` returns top-level `warnings: list[str]` in addition to each
candidate's `risk_flag`:

- `"⚠️ <shop name>: outstanding ₹<amount> over credit limit ₹<limit>"` for each
  candidate with `risk_flag: "over_limit"` (formatted INR, e.g. `₹62,000`).
- `"⚠️ <N> shops ka track record nahi hai (New) — ranking sirf outstanding ke hisaab se"`
  when at least one candidate has label `New`.

P1 v1.1 tool descriptions are frozen and do not mention `warnings`. Instead,
`app/core/owner_orchestrator.py` (`handle_owner_message`) scans
`result.tool_calls[*]["result"]["warnings"]`, dedupes them, and prepends them to the
owner's final reply after the LLM formats the shortlist. The warnings are therefore
always shown regardless of model behaviour, including P5 fallback paths.
