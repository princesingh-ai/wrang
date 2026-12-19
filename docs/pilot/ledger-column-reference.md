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
| `full` | `.xlsx` with recognisable `Master` and `Invoices` sheets | Commits both sheets |
| `transactions` | `shop_name`, date, `amount` | Preview only in this release; commit returns a clear message |
| `orders` | `shop_name`, date, `amount` | Preview only in this release; commit returns a clear message |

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
