# Ledger Column Reference

Headers are matched case-insensitively with spaces and punctuation removed, so
`Invoice No`, `invoice_number`, `Invoice #` all match the same field. Unknown columns
are kept in `import_rows.raw_json` and otherwise ignored. No LLM maps columns.

## Fields and accepted column names (aliases)

| Field | Accepted column names (examples) | Example value |
|-------|----------------------------------|---------------|
| `shop_name` (required) | Shop, Shop Name, Party, Party Name, Name, Firm Name, Customer, Buyer Name, Account Name, Ledger Name, Dealer, Client | `Sharma Traders` |
| `external_id` | Party ID, Party Code, Ledger ID/Code, Customer ID, Shop ID, Account ID, External ID, Code, ID | `S-001` |
| `phone` | Phone, Phone No/Number, Mobile, Mobile No/Number, Contact, Contact No/Number, Ph No, Cell, Telephone, Tel | `9876543210` or `+91 98765 43210` |
| `whatsapp_number` | WhatsApp, WhatsApp No/Number, WA No/Number | `9876543210` |
| `email` | Email, Email ID/Address, E-mail, E-mail ID, Mail, Mail ID | `sharma@traders.in` |
| `credit_limit` | Credit Limit, Limit, Credit, Max Limit, CL | `50000` |
| `outstanding` (preview total only) | Outstanding, Outstanding Amount, Balance, Closing Balance, Balance Due, Pending, Amount Due | `15000` |
| `invoice_no` (invoices) | Invoice No/Number, Invoice, Invoice #, Bill No/Number, Bill, Inv No, Voucher No/Number | `INV-2027-001` |
| `amount` (invoices/transactions/orders) | Amount, Amt, Invoice Amount, Bill Amount, Bill Value, Total, Total Amount, Net Amount, Payable, Value | `₹1,250.50` |
| `due_date` (invoices) | Due Date, Payment Due Date, Due On, Expiry Date, Due | `15-01-2027` |
| `invoice_date` (fallback date) | Invoice Date, Bill Date, Invoice DT, Bill DT | `2027-01-10` |
| `transaction_date` | Transaction Date, Txn Date, Payment Date, Receipt Date, Value Date, Date | `12-01-2027` |
| `order_date` | Order Date, PO Date, Date | `12-01-2027` |
| `order_no` | Order No/Number/ID, PO No/Number, Purchase Order No, Order | `PO-101` |
| `mode` | Mode, Payment Mode, Pay Mode, Method, Payment Method, Txn Mode, Payment Type, Type | `UPI` |
| `reference` | Reference, Ref, Ref No, UTR, UTR No, Transaction ID, Txn ID, Cheque No, Receipt No | `UTR123456` |
| `external_id` (transactions) | Txn ID, Transaction ID, Payment ID, Receipt No/Number, Payment No/Number | `TX-2027-001` |
| `direction` | Stored as `credit` for imported payments (not a column) | `credit` |
| `source` | Stored as `import` for file imports, `razorpay_webhook` for Razorpay captures | `import` |
| `status` | Status, Order Status, Invoice Status, State | `open` / `pending` |
| `items` | Items, Item, Products, Product, Particulars, Item Details | `2x Fan, 1x Wire` |
| `notes` | Notes, Note, Remark(s), Narration, Description, Comment | `January bill` |
| `source` | Source | `tally` |

A generic `Date` column is interpreted per import type (invoices → due date,
transactions → transaction date, orders → order date).

## Import types and required columns

| Type | Required columns | Commit behaviour |
|------|------------------|------------------|
| `master` | `shop_name` | Create/update shops (phone, WhatsApp, email, credit limit, external ID) |
| `invoices` | `shop_name`, `invoice_no`, `amount`, and a date (`due_date` or `invoice_date`) | Create shops if needed + open invoices |
| `full` | `.xlsx` with recognisable `Master` and `Invoices` sheets (transaction rows also supported) | Commits shops, invoices and transactions |
| `transactions` | `shop_name`, date, `amount` | Commits credit transactions, updates shop stats, recomputes credit score per affected shop |
| `orders` | `shop_name`, date, `amount` | Preview only in this release; commit returns a clear message |

Transaction rows are also auto-detected from headers like Receipt/Payment/Paid/Received,
Receipt No, Voucher or transaction date/mode/reference plus amount.

### Transaction import rules

- **Validation**: amount must be > 0; date must parse; shop must resolve by name or
  `external_id` (missing shop = row error `shop not found — pehle master file import karein`).
- **Methods** are normalized to `upi | cash | cheque | bank | wallet | other`; the original
  text is kept in `raw_method`.
- **Dedupe**: `external_id` when present; otherwise `(shop_id, transaction_date, amount,
  invoice_no)`. Re-imports skip already-imported rows and preview shows
  `transactions: N total, X new, Y already imported (skip)`.
  **Recommend providing a transaction ID / voucher number column for reliable re-import.**
  When valid rows lack both `external_id` and `reference`, preview shows
  `⚠️ N transactions have no transaction ID — re-import dedupe will use
  date+amount+invoice. Duplicate-looking rows will be skipped on re-import.`
- **Split invoice + payment rows**: a row that has both invoice fields (`invoice_no`,
  amount, invoice/due date) and payment fields (payment date, mode/reference) splits into
  an invoice row plus a transaction row referencing the same `invoice_no`. The invoice is
  created first, then the transaction.
- **Commit**: inserts transactions (`direction='credit'`, `source='import'`), updates
  shop transaction stats, and recomputes each affected shop's credit score. Commit reply
  includes `Scores updated for N shops: X Reliable, Y Okay, Z Risky` (plus `W New` when
  any shop has fewer than 5 transactions).

## Value rules

- **Dates**: `DD-MM-YYYY`, `DD/MM/YYYY`, `YYYY-MM-DD`, `YYYY/MM/DD`, `DD-MM-YY`,
  `DD/MM/YY`; Excel date cells and Excel serial numbers are supported. Output ISO date;
  bad date = row error.
- **Amount**: strip `₹`, `Rs`, `INR`, commas and spaces; must be numeric and > 0.
  Stored as integer paise.
- **Phone / WhatsApp**: keep digits only; 10 digits → prefix `+91`; 12 digits starting
  `91` → prefix `+`; anything else = row error. Stored as normalized E.164.
- **Email**: basic `user@domain` check; bad email = row error.
- **Credit limit**: numeric ≥ 0.
- **Spotting type from headers** (deterministic):
  `invoice_no + amount` → invoices; `order_no/order_date + amount` → orders;
  transaction date/mode/reference + amount → transactions; `shop_name` + contact /
  external ID / credit limit / outstanding → master. Low confidence asks the owner
  (1/2/3/4).

## Credit score fields (shop)

Imported payment history drives a deterministic credit score (never LLM). Stored on
`shops`: `total_transactions`, `total_paid_amount`, `avg_days_late`, `on_time_pct`,
`last_transaction_date`, `last_transaction_mode`, `credit_score`, `credibility_label`,
`score_computed_at`, `shop_score_components_json`, `score_override_label`,
`score_override_reason`, `overridden_at`, `overridden_by`.

- Fewer than 5 credit transactions → score `NULL`, label `New`.
- 5+ transactions → uses the last 12 credit transactions plus the last 12 paid invoices
  that have a matching credit transaction (same shop, case-insensitive `invoice_no`).
  `on_time_pct` / `avg_days_late` exclude paid-without-transaction, open and disputed
  invoices from the denominator.
  `dispute_rate = min(1, disputed / max(total, 1))` over the last 12 shop invoices,
  counting only `status='disputed'`.
  `payment_consistency = max(0, 1 - pstdev(days_late) / 14)`, so a perfect shop gets
  1.0 and a small 2-day slip stays ≥ 0.85.
  Formula:
  `round(35*on_time_pct + 20*(1-min(avg_days_late/30,1)) + 20*(1-dispute_rate) +
  15*payment_consistency + 10*(recency*0.5 + volume*0.5))`.
- Labels: `Reliable` ≥ 80, `Okay` 50–79, `Risky` < 50. If a paid invoice has no
  `due_date`, due date falls back to `created_at + 7 days`.
- Owner override (`/score_override <shop> <label> <reason>`) accepts `reliable`, `okay`
  or `risky` case-insensitively, rejects invalid labels or shops from another business,
  and changes the displayed label and reason only (`credit_score` and
  `score_computed_at` stay unchanged). `overridden_at` / `overridden_by` record who set
  it; audit action is `score_override`. `/score_reset <shop>` clears override label,
  reason, `overridden_at` and `overridden_by`, restores the computed label, and writes
  audit action `score_reset`.
