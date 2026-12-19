"""Deterministic ledger import: parse XLSX/CSV, fuzzy-map columns, validate, dedupe.

LLM never decides row validity, amounts, or dedupe — only this module does.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Import, ImportRow, Invoice, Shop, Transaction
from app.models.base import utcnow
from app.services.credit_score import recompute_shop_score

IMPORT_TYPES = ("master", "invoices", "transactions", "orders", "full")


class ImportFileError(ValueError):
    """User-fixable file problem with a clear owner-facing message."""


class ImportFlowError(ValueError):
    """Invalid import state transition."""


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


ALIASES: dict[str, str] = {}


def _add(field_name: str, *names: str) -> None:
    for name in names:
        ALIASES[_norm(name)] = field_name


_add("shop_name", "shop", "shop name", "party", "party name", "name", "firm", "firm name",
     "customer", "customer name", "buyer", "buyer name", "account", "account name",
     "ledger", "ledger name", "dealer", "dealer name", "client", "client name")
_add("external_id", "party id", "party code", "ledger id", "ledger code", "customer id",
     "shop id", "account id", "external id", "external_id", "code", "id")
_add("phone", "phone", "phone no", "phone number", "mobile", "mobile no", "mobile number",
     "contact", "contact no", "contact number", "ph", "ph no", "cell", "cell no",
     "telephone", "tel")
_add("whatsapp_number", "whatsapp", "whatsapp no", "whatsapp number", "wa no",
     "wa number", "whatsapp number")
_add("email", "email", "email id", "email address", "e-mail", "e-mail id", "mail", "mail id")
_add("credit_limit", "credit limit", "limit", "credit", "max limit", "cl")
_add("outstanding", "outstanding", "outstanding amount", "balance", "closing balance",
     "balance due", "pending", "pending amount", "amount due")
_add("invoice_no", "invoice no", "invoice number", "invoice", "invoice #", "bill no",
     "bill number", "bill", "bill #", "inv no", "inv number", "voucher no",
     "voucher number", "voucher", "against invoice", "against bill")
_add("amount", "amount", "amt", "invoice amount", "bill amount", "total", "total amount",
     "bill value", "net amount", "payable", "invoice total", "value", "receipt", "paid",
     "received", "payment", "receipt amount", "paid amount", "received amount",
     "payment amount", "payment received", "collection")
_add("due_date", "due date", "payment due date", "due on", "expiry date", "due")
_add("invoice_date", "invoice date", "bill date", "invoice dt", "bill dt")
_add("transaction_date", "transaction date", "txn date", "payment date", "receipt date",
     "value date", "paid date", "received date", "payment dt", "receipt dt")
_add("order_date", "order date", "po date")
_add("order_no", "order no", "order number", "order id", "po no", "po number",
     "purchase order no", "order")
_add("mode", "mode", "payment mode", "pay mode", "method", "payment method",
     "txn mode", "payment type", "pay type", "type")
_add("reference", "reference", "ref", "ref no", "reference no", "utr", "utr no",
     "cheque no", "check no", "payment ref", "receipt no", "payment no",
     "payment number", "receipt number")
_add("external_id", "txn id", "transaction id", "payment id")
_add("status", "status", "order status", "invoice status", "state")
_add("items", "items", "item", "products", "product", "particulars", "item details",
     "item description")
_add("notes", "notes", "note", "remark", "remarks", "narration", "description", "comment")
_add("source", "source")
# Generic "date" is resolved per import type below.
_add("date", "date", "dt")

TYPE_HEADER_FIELDS: dict[str, tuple[str, ...]] = {
    "master": ("shop_name",),
    "invoices": ("shop_name", "invoice_no", "amount"),
    "transactions": ("amount",),
    "orders": ("shop_name", "amount"),
}
TYPE_REQUIRED_HINTS: dict[str, str] = {
    "master": "Shop Name",
    "invoices": "Shop Name, Invoice No, Amount, Due Date",
    "transactions": "Shop Name, Date, Amount",
    "orders": "Shop Name, Order Date, Amount",
}


@dataclass
class RawRow:
    row_index: int
    raw: dict[str, Any]
    headers: list[str] = field(default_factory=list)


@dataclass
class Sheet:
    name: str
    headers: list[str]
    rows: list[RawRow]


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _load_sheets(filename: str, data: bytes) -> list[Sheet]:
    if not data:
        raise ImportFileError("File khali hai (0 bytes).")
    lower = filename.lower()
    if lower.endswith(".xls"):
        raise ImportFileError(
            "Purani .xls file support nahi hai. Excel me khol kar .xlsx ya CSV me save karein."
        )
    if lower.endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        reader = csv.reader(io.StringIO(text))
        all_rows = [r for r in reader]
        return [_sheet_from_matrix("CSV", all_rows)]
    if lower.endswith(".xlsx"):
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise ImportFileError(
                "Ye file password-protected ho sakti hai ya purani .xls hai. "
                "Password hata kar .xlsx me save karein."
            )
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "password" in msg.lower() or "encrypted" in msg.lower():
                raise ImportFileError(
                    "Ye file password-protected hai. Password hata kar bhejein."
                ) from None
            raise ImportFileError(
                "XLSX file padhi nahi ja saki. File corrupt ya invalid ho sakti hai."
            ) from None
        sheets: list[Sheet] = []
        try:
            for ws in wb.worksheets:
                matrix = [list(row) for row in ws.iter_rows(values_only=True)]
                sheet = _sheet_from_matrix(ws.title, matrix)
                if sheet.rows or sheet.headers:
                    sheets.append(sheet)
        finally:
            wb.close()
        if not sheets:
            raise ImportFileError("Workbook me koi data sheet nahi mili.")
        return sheets
    raise ImportFileError("Sirf .xlsx, .xls (convert karke) ya .csv file bhejein.")


def _sheet_from_matrix(name: str, matrix: list[list[Any]]) -> Sheet:
    header_idx = None
    for idx, row in enumerate(matrix):
        if row is not None and any(cell is not None and str(cell).strip() != "" for cell in row):
            header_idx = idx
            break
    if header_idx is None:
        return Sheet(name=name, headers=[], rows=[])
    raw_headers = matrix[header_idx]
    headers: list[str] = []
    seen: dict[str, int] = {}
    for col in raw_headers:
        h = str(col).strip() if col is not None else ""
        if not h:
            h = f"column_{len(headers) + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h}_{seen[h]}"
        else:
            seen[h] = 0
        headers.append(h)
    rows: list[RawRow] = []
    for offset, values in enumerate(matrix[header_idx + 1:], start=header_idx + 2):
        if values is None or all(v is None or str(v).strip() == "" for v in values):
            continue
        row = {
            headers[i]: _jsonable(values[i]) if i < len(values) else None
            for i in range(len(headers))
        }
        rows.append(RawRow(row_index=offset, raw=row, headers=headers))
    return Sheet(name=name, headers=headers, rows=rows)


def map_headers(headers: list[str], import_type: str) -> dict[str, str]:
    """Map original header -> canonical field for a type (case/punct-insensitive)."""
    mapping: dict[str, str] = {}
    for h in headers:
        key = _norm(h)
        canonical = ALIASES.get(key)
        if canonical == "date":
            canonical = {
                "invoices": "due_date",
                "transactions": "transaction_date",
                "orders": "order_date",
            }.get(import_type)
        if canonical and canonical not in mapping.values():
            mapping[h] = canonical
    return mapping


def _mapped(row: RawRow, mapping: dict[str, str]) -> dict[str, Any]:
    return {field_name: row.raw.get(header) for header, field_name in mapping.items()}


TXN_HEADER_SIGNALS = {
    "receipt",
    "receiptno",
    "receiptnumber",
    "payment",
    "paymentno",
    "paymentnumber",
    "paid",
    "received",
    "voucher",
    "voucherno",
    "voucherem",
    "againstinvoice",
    "againstbill",
    "txnid",
    "transactionid",
    "paymentid",
}


def detect_type_from_headers(headers: list[str]) -> tuple[str, float]:
    fields = {ALIASES.get(_norm(h), "") for h in headers}
    if not fields - {""}:
        return "master", 0.0
    raw = _norm_headers(headers)
    txn_signal = bool(
        fields & {"transaction_date", "mode", "reference"}
        or raw & TXN_HEADER_SIGNALS
    )
    if txn_signal and "amount" in fields:
        if fields & {"invoice_no"} and raw & {"invoicedate", "billdate", "duedate"}:
            # Mixed invoice+payment rows are split internally by the transactions import.
            return "transactions", 0.9 if fields & {"shop_name", "external_id"} else 0.75
        return "transactions", 0.9 if fields & {"shop_name", "external_id"} else 0.75
    if "invoice_no" in fields and "amount" in fields:
        conf = 0.98 if "shop_name" in fields else 0.75
        if fields & {"due_date", "invoice_date"}:
            conf = min(0.99, conf + 0.01)
        return "invoices", conf
    if "order_no" in fields or "order_date" in fields:
        if "amount" in fields:
            return "orders", 0.9 if "shop_name" in fields else 0.7
    contact = {"phone", "whatsapp_number", "email", "credit_limit", "external_id", "outstanding"}
    if "shop_name" in fields and fields & contact:
        return "master", 0.85
    if "shop_name" in fields:
        return "master", 0.55
    return "master", 0.1


def _norm_headers(headers: list[str]) -> set[str]:
    return {_norm(h) for h in headers}


def detect_import_type(filename: str, data: bytes) -> tuple[str, float]:
    sheets = _load_sheets(filename, data)
    recognized: list[str] = []
    for sheet in sheets:
        if not sheet.headers:
            continue
        t, conf = detect_type_from_headers(sheet.headers)
        if conf >= 0.6 and t not in recognized:
            recognized.append(t)
    if len(recognized) >= 2:
        return "full", 0.95
    if len(sheets) > 1 and recognized:
        return recognized[0], 0.75
    if sheets and sheets[0].headers:
        return detect_type_from_headers(sheets[0].headers)
    return "master", 0.0


def detect_type_text(file_preview: str) -> tuple[str, float]:
    headers = [h.strip() for h in re.split(r"[,\t\n;|]+", file_preview or "") if h.strip()]
    return detect_type_from_headers(headers)


def _is_split_invoice_tx(sheet: Sheet, mapping: dict[str, str]) -> bool:
    values = set(mapping.values())
    if not {"invoice_no", "amount"} <= values:
        return False
    raw = _norm_headers(sheet.headers)
    has_invoice_date = bool(values & {"invoice_date", "due_date"})
    has_payment_cols = bool(
        values & {"mode", "reference", "transaction_date"}
        or raw & {"receipt", "payment", "paid", "received"}
    )
    return has_invoice_date and has_payment_cols


def _tx_entries(
    entity_type: str, sheet: Sheet, row: RawRow, mapping: dict[str, str]
) -> list[tuple[str, RawRow, dict[str, str]]]:
    if entity_type != "transactions" or not _is_split_invoice_tx(sheet, mapping):
        return [(entity_type, row, mapping)]
    inv_mapping = dict(mapping)
    if "due_date" not in inv_mapping.values() and "invoice_date" not in inv_mapping.values():
        for header, field_name in mapping.items():
            if field_name == "transaction_date":
                inv_mapping[header] = "due_date"
                break
    # Drop transaction-only fields from invoice mapping so invoice parsing stays clean.
    inv_mapping = {
        h: f for h, f in inv_mapping.items() if f not in ("mode", "reference", "direction")
    }
    return [("invoices", row, inv_mapping), ("transactions", row, mapping)]


def _select_rows(
    sheets: list[Sheet], import_type: str
) -> list[tuple[str, RawRow, dict[str, str]]]:
    """Return (entity_type, row, header_mapping) for the requested type/full workbook."""
    out: list[tuple[str, RawRow, dict[str, str]]] = []
    if import_type == "full":
        matched = False
        for sheet in sheets:
            stype, conf = detect_type_from_headers(sheet.headers)
            if conf < 0.5:
                continue
            mapping = map_headers(sheet.headers, stype)
            missing = [f for f in TYPE_HEADER_FIELDS.get(stype, ()) if f not in mapping.values()]
            if missing:
                continue
            matched = True
            for row in sheet.rows:
                out.extend(_tx_entries(stype, sheet, row, mapping))
        if not matched:
            raise ImportFileError(
                "Workbook me Master/Invoices wali sheet nahi mili. Column headers check karein."
            )
        return out
    for sheet in sheets:
        mapping = map_headers(sheet.headers, import_type)
        required = TYPE_HEADER_FIELDS[import_type]
        if all(f in mapping.values() for f in required):
            for row in sheet.rows:
                out.extend(_tx_entries(import_type, sheet, row, mapping))
            return out
    # Also accept a sheet with generic "Date" header for date-based types.
    expected = TYPE_REQUIRED_HINTS[import_type]
    raise ImportFileError(
        f"File me {import_type} wali sheet/columns nahi mile. Expected columns: {expected}."
    )


def parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _excel_serial(value)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", text):
        return _excel_serial(float(text))
    text = text.split(" ")[0].split("T")[0]
    for fmt in (
        "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%Y/%m/%d",
        "%d-%m-%y", "%d/%m/%y", "%d.%m.%Y", "%d.%m.%y",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _excel_serial(value: float) -> date | None:
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    if n < 1 or n > 2958465:
        return None
    return date(1899, 12, 30) + timedelta(days=n)


def parse_amount(value: Any, *, allow_zero: bool = False) -> int:
    """Return integer paise; raise ValueError with owner-facing message."""
    if value is None or isinstance(value, bool):
        raise ValueError("amount missing")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("amount missing")
        text = re.sub(r"(?i)(₹|rs\.?|inr)", "", text)
        text = text.replace(",", "").replace(" ", "")
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError("amount not a number") from exc
    elif isinstance(value, (int, float, Decimal)):
        dec = Decimal(str(value))
    else:
        raise ValueError("amount not a number")
    if not dec.is_finite():
        raise ValueError("amount not a number")
    if dec < 0 or (dec == 0 and not allow_zero):
        raise ValueError("amount must be greater than 0")
    paise = int((dec * 100).to_integral_value())
    if paise <= 0 and not allow_zero:
        raise ValueError("amount must be greater than 0")
    return paise


def normalize_phone(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 10:
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    raise ValueError("phone invalid")


def validate_email(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", text):
        raise ValueError("email invalid")
    return text


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_method(value: Any) -> str | None:
    """Normalize ledger payment method to upi|cash|cheque|bank|wallet|other."""
    text = _clean_text(value)
    if not text:
        return None
    low = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    if "cheque" in low or "check" in low or "chq" in low or low == "dd":
        return "cheque"
    if "cash" in low:
        return "cash"
    if "wallet" in low:
        return "wallet"
    if any(
        k in low
        for k in ("upi", "gpay", "google pay", "phonepe", "phone pe", "bhim", "paytm")
    ):
        return "upi"
    if any(
        k in low
        for k in ("bank", "neft", "rtgs", "imps", "transfer", "netbanking", "net banking")
    ):
        return "bank"
    return "other"


def _shop_identity(parsed: dict[str, Any]) -> tuple[str, str]:
    ext = parsed.get("external_id")
    if ext:
        return ("ext", str(ext))
    return ("name", str(parsed.get("shop_name", "")).strip().lower())


def _invoice_key(invoice_no: Any) -> str:
    if invoice_no is None:
        return ""
    return str(invoice_no).strip().lower()


def _tx_key(
    shop_ref: Any,
    transaction_date: Any,
    amount_paise: Any,
    invoice_no: Any,
) -> tuple[Any, str, int, str]:
    return (
        shop_ref,
        str(transaction_date or ""),
        int(amount_paise or 0),
        _invoice_key(invoice_no),
    )


def _amount_to_paise(value: Any) -> int:
    if value is None:
        return 0
    return int((Decimal(str(value)) * 100).to_integral_value())


def parse_row(entity_type: str, row: RawRow, mapping: dict[str, str]) -> tuple[dict, list[str]]:
    values = _mapped(row, mapping)
    parsed: dict[str, Any] = {}
    errors: list[str] = []
    name = _clean_text(values.get("shop_name"))
    ext = _clean_text(values.get("external_id"))
    if not name and not (entity_type == "transactions" and ext):
        errors.append("shop name missing")
    else:
        if name:
            parsed["shop_name"] = name
    if ext:
        parsed["external_id"] = ext
    for field_name in ("phone", "whatsapp_number"):
        raw_val = values.get(field_name)
        if raw_val is not None and str(raw_val).strip() != "":
            try:
                parsed[field_name] = normalize_phone(raw_val)
            except ValueError:
                errors.append(f"{field_name.replace('_', ' ')} invalid")
    raw_email = values.get("email")
    if raw_email is not None and str(raw_email).strip() != "":
        try:
            parsed["email"] = validate_email(raw_email)
        except ValueError:
            errors.append("email invalid")
    if values.get("credit_limit") is not None and str(values.get("credit_limit")).strip() != "":
        try:
            parsed["credit_limit"] = parse_amount(
                values.get("credit_limit"), allow_zero=True
            ) / 100
        except ValueError:
            errors.append("credit limit not a number")
    if values.get("outstanding") is not None and str(values.get("outstanding")).strip() != "":
        try:
            parsed["outstanding_paise"] = parse_amount(values.get("outstanding"), allow_zero=True)
        except ValueError:
            errors.append("outstanding not a number")

    if entity_type == "master":
        pass
    elif entity_type == "invoices":
        invoice_no = _clean_text(values.get("invoice_no"))
        if not invoice_no:
            errors.append("invoice no missing")
        else:
            parsed["invoice_no"] = invoice_no
        if values.get("amount") is None or str(values.get("amount")).strip() == "":
            errors.append("amount missing")
        else:
            try:
                parsed["amount_paise"] = parse_amount(values.get("amount"))
            except ValueError as exc:
                errors.append(str(exc))
        due = values.get("due_date")
        if due is None or str(due).strip() == "":
            due = values.get("invoice_date")
        parsed_due = parse_date(due)
        if parsed_due is None:
            errors.append("invalid due date")
        else:
            parsed["due_date"] = parsed_due.isoformat()
    elif entity_type == "transactions":
        txn_date = parse_date(values.get("transaction_date") or values.get("due_date"))
        if txn_date is None:
            errors.append("invalid transaction date")
        else:
            parsed["transaction_date"] = txn_date.isoformat()
        if values.get("amount") is None or str(values.get("amount")).strip() == "":
            errors.append("amount missing")
        else:
            try:
                parsed["amount_paise"] = parse_amount(values.get("amount"))
            except ValueError as exc:
                errors.append(str(exc))
        for key in ("invoice_no", "reference", "notes", "source"):
            val = _clean_text(values.get(key))
            if val:
                parsed[key] = val
        mode = _clean_text(values.get("mode"))
        if mode:
            parsed["mode"] = mode
            parsed["raw_method"] = mode
            parsed["method"] = normalize_method(mode)
    elif entity_type == "orders":
        order_date = parse_date(values.get("order_date") or values.get("due_date"))
        if order_date is None:
            errors.append("invalid order date")
        else:
            parsed["order_date"] = order_date.isoformat()
        if values.get("amount") is None or str(values.get("amount")).strip() == "":
            errors.append("amount missing")
        else:
            try:
                parsed["amount_paise"] = parse_amount(values.get("amount"))
            except ValueError as exc:
                errors.append(str(exc))
        for key in ("order_no", "status", "items", "notes"):
            val = _clean_text(values.get(key))
            if val:
                parsed[key] = val
    return parsed, errors


def _existing_maps(shops: list[Shop]) -> tuple[dict[tuple[str, str], Shop], dict[str, Shop]]:
    by_ext: dict[tuple[str, str], Shop] = {}
    by_name: dict[str, Shop] = {}
    for shop in shops:
        if shop.external_id:
            by_ext[("ext", str(shop.external_id))] = shop
        if "name" not in by_name:
            by_name[("name", shop.name.strip().lower())] = shop
    return by_ext, by_name


async def preview_import(
    session: AsyncSession,
    business_id: str,
    *,
    filename: str,
    data: bytes | None = None,
    import_type: str,
    file_path: str | None = None,
    uploaded_by_telegram_id: int | None = None,
    existing_import_id: str | None = None,
) -> dict:
    if import_type not in IMPORT_TYPES:
        raise ImportFlowError(f"invalid import type: {import_type}")
    existing_import = None
    if existing_import_id:
        existing_import = (
            await session.execute(
                select(Import).where(
                    Import.id == existing_import_id, Import.business_id == business_id
                )
            )
        ).scalar_one_or_none()
        if existing_import is None:
            raise ImportFlowError("import not found")
        if existing_import.file_path:
            p = Path(existing_import.file_path)
            if p.exists():
                data = p.read_bytes()
        if data is None:
            raise ImportFileError("Import file ab available nahi hai; dobara upload karein.")
    if data is None:
        raise ImportFileError("File data missing.")

    sheets = _load_sheets(filename, data)
    entries = _select_rows(sheets, import_type)
    if not entries:
        raise ImportFileError("File me koi data row nahi mili.")

    shops = list(
        (await session.execute(select(Shop).where(Shop.business_id == business_id)))
        .scalars()
        .all()
    )
    by_ext, by_name = _existing_maps(shops)
    invoice_rows = (
        await session.execute(
            select(Invoice.shop_id, Invoice.invoice_no).where(
                Invoice.business_id == business_id
            )
        )
    ).all()
    existing_invoices = {(sid, _invoice_key(no)) for sid, no in invoice_rows}
    existing_tx = (
        await session.execute(
            select(Transaction).where(Transaction.business_id == business_id)
        )
    ).scalars().all()
    existing_tx_ext = {str(tx.external_id) for tx in existing_tx if tx.external_id}
    existing_tx_keys = {
        _tx_key(
            tx.shop_id,
            tx.transaction_date.isoformat() if tx.transaction_date else "",
            _amount_to_paise(tx.amount),
            tx.invoice_no,
        )
        for tx in existing_tx
        if tx.direction == "credit"
    }

    valid_rows: list[dict] = []
    errors: list[dict] = []
    sample_rows: list[dict] = []
    seen_invoices: dict[tuple[Any, str], int] = {}
    seen_shop_keys: set[tuple[str, str]] = set()
    existing_shop_keys: set[tuple[str, str]] = set()
    new_shop_keys: set[tuple[str, str]] = set()
    declared_shop_keys: set[tuple[str, str]] = set()
    seen_by_ext: dict[tuple[str, str], tuple[str, str]] = {}
    seen_by_name: dict[tuple[str, str], tuple[str, str]] = {}
    invoices_existing = 0
    outstanding_paise = 0
    tx_total = 0
    tx_new = 0
    tx_existing = 0
    tx_shops: set[Any] = set()
    seen_tx_ext: set[str] = set()
    seen_tx_keys: set[tuple[Any, str, int, str]] = set()
    tx_missing_id = 0

    for entity_type, row, mapping in entries:
        parsed, row_errors = parse_row(entity_type, row, mapping)
        shop_key: tuple[str, str] | None = None
        if "shop_name" in parsed or (
            "external_id" in parsed and entity_type in ("invoices", "transactions")
        ):
            shop_key = _shop_identity(parsed)
        if entity_type == "invoices" and "invoice_no" in parsed and shop_key is not None:
            key = (shop_key, _invoice_key(parsed["invoice_no"]))
            if key in seen_invoices:
                row_errors.append(f"dup invoice (pehle row {seen_invoices[key]} me)")
            else:
                seen_invoices[key] = row.row_index
        if not row_errors:
            parsed["_entity_type"] = entity_type
            if (
                entity_type == "transactions"
                and not parsed.get("external_id")
                and not parsed.get("reference")
            ):
                tx_missing_id += 1
            existing_shop = None
            canonical = shop_key
            if shop_key is not None:
                ext = parsed.get("external_id")
                name = parsed.get("shop_name")
                ext_key = ("ext", str(ext)) if ext else None
                name_key = ("name", str(name).strip().lower()) if name else None
                if ext_key and ext_key in by_ext:
                    existing_shop = by_ext[ext_key]
                elif name_key and name_key in by_name and (
                    ext_key is None or entity_type == "transactions"
                ):
                    existing_shop = by_name[name_key]
                if existing_shop is not None:
                    canonical = ("id", existing_shop.id)
                    existing_shop_keys.add(canonical)
                else:
                    canonical = seen_by_ext.get(ext_key) if ext_key else None
                    if canonical is None and name_key is not None:
                        canonical = seen_by_name.get(name_key)
                    if canonical is None:
                        canonical = ext_key or name_key or shop_key
                    if entity_type == "transactions" and canonical not in declared_shop_keys:
                        new_shop_keys.discard(canonical)
                    elif entity_type != "transactions":
                        new_shop_keys.add(canonical)
                if ext_key:
                    seen_by_ext[ext_key] = canonical
                if name_key:
                    seen_by_name[name_key] = canonical
                seen_shop_keys.add(canonical)
                parsed["_shop_key"] = list(canonical)
                if entity_type in ("master", "invoices"):
                    declared_shop_keys.add(canonical)
            if entity_type == "invoices":
                shop_ref = existing_shop.id if existing_shop is not None else canonical
                if (shop_ref, _invoice_key(parsed["invoice_no"])) in existing_invoices:
                    invoices_existing += 1
                    parsed["_existing_invoice"] = True
                else:
                    outstanding_paise += int(parsed.get("amount_paise", 0))
            elif entity_type == "master":
                if "outstanding_paise" in parsed:
                    outstanding_paise += int(parsed["outstanding_paise"])
            elif entity_type == "transactions":
                allowed_shop = (
                    existing_shop is not None
                    or (canonical is not None and canonical in declared_shop_keys)
                )
                if not allowed_shop:
                    row_errors.append(
                        "shop not found — pehle master file import karein"
                    )
                else:
                    shop_ref = existing_shop.id if existing_shop is not None else canonical
                    tx_total += 1
                    tx_shops.add(shop_ref)
                    ext_val = parsed.get("external_id")
                    duplicate = False
                    if ext_val:
                        ext_text = str(ext_val)
                        if ext_text in existing_tx_ext or ext_text in seen_tx_ext:
                            duplicate = True
                        else:
                            seen_tx_ext.add(ext_text)
                    else:
                        tx_key = _tx_key(
                            shop_ref,
                            parsed.get("transaction_date"),
                            parsed.get("amount_paise"),
                            parsed.get("invoice_no"),
                        )
                        if tx_key in existing_tx_keys or tx_key in seen_tx_keys:
                            duplicate = True
                        else:
                            seen_tx_keys.add(tx_key)
                    if duplicate:
                        tx_existing += 1
                        parsed["_existing_transaction"] = True
                    else:
                        tx_new += 1
        valid_rows.append(
            {
                "row": row,
                "parsed": parsed,
                "status": "invalid" if row_errors else "valid",
                "errors": row_errors,
                "entity_type": entity_type,
            }
        )
        if row_errors:
            errors.append({"row_index": row.row_index, "message": "; ".join(row_errors)})
        elif len(sample_rows) < 3:
            sample_rows.append(parsed)

    valid_count = sum(1 for item in valid_rows if item["status"] == "valid")
    error_count = len(errors)
    tx_stats = {
        "total": tx_total,
        "new": tx_new,
        "existing": tx_existing,
        "shops_affected": len(tx_shops),
    }
    warnings: list[str] = []
    if tx_missing_id:
        warnings.append(
            f"⚠️ {tx_missing_id} transactions have no transaction ID — re-import "
            "dedupe will use date+amount+invoice. Duplicate-looking rows will be "
            "skipped on re-import."
        )
    summary = {
        "valid_count": valid_count,
        "error_count": error_count,
        "errors": errors[:100],
        "warnings": warnings,
        "duplicates": {
            "shops_existing": len(existing_shop_keys),
            "invoices_existing": invoices_existing,
            "transactions_existing": tx_existing,
        },
        "totals": {
            "outstanding": outstanding_paise / 100,
            "new_shops": len(new_shop_keys),
            "shops": len(seen_shop_keys),
            "transactions_total": tx_total,
            "transactions_new": tx_new,
            "transactions_existing": tx_existing,
            "shops_affected": len(tx_shops),
        },
        "transactions": tx_stats,
    }

    if existing_import is None:
        imp = Import(
            business_id=business_id,
            type=import_type,
            file_name=filename,
            file_path=file_path,
            status="previewed",
            row_count=len(valid_rows),
            valid_count=valid_count,
            error_count=error_count,
            summary_json=summary,
            uploaded_by_telegram_id=uploaded_by_telegram_id,
        )
        session.add(imp)
        await session.flush()
    else:
        imp = existing_import
        imp.type = import_type
        imp.file_name = filename
        imp.row_count = len(valid_rows)
        imp.valid_count = valid_count
        imp.error_count = error_count
        imp.summary_json = summary
        imp.status = "previewed"
        imp.error_message = None
        await session.execute(delete(ImportRow).where(ImportRow.import_id == imp.id))

    for item in valid_rows:
        row = item["row"]
        mapping = {}
        session.add(
            ImportRow(
                import_id=imp.id,
                row_index=row.row_index,
                raw_json=row.raw,
                parsed_json=item["parsed"] if item["status"] == "valid" else None,
                status=item["status"],
                error_message="; ".join(item["errors"]) or None,
            )
        )
    await session.flush()
    return {
        "import_id": imp.id,
        "type": import_type,
        "valid_count": valid_count,
        "error_count": error_count,
        "sample_rows": sample_rows,
        "errors": errors[:100],
        "duplicates": summary["duplicates"],
        "totals": summary["totals"],
        "transactions": tx_stats,
        "warnings": warnings,
    }


async def record_failed_import(
    session: AsyncSession,
    business_id: str,
    *,
    filename: str,
    import_type: str,
    error_message: str,
    file_path: str | None = None,
    uploaded_by_telegram_id: int | None = None,
) -> Import:
    imp = Import(
        business_id=business_id,
        type=import_type if import_type in IMPORT_TYPES else "master",
        file_name=filename,
        file_path=file_path,
        status="failed",
        row_count=0,
        valid_count=0,
        error_count=0,
        summary_json={},
        error_message=error_message,
        uploaded_by_telegram_id=uploaded_by_telegram_id,
    )
    session.add(imp)
    await session.flush()
    return imp


async def commit_import(session: AsyncSession, business_id: str, import_id: str) -> dict:
    imp = (
        await session.execute(
            select(Import).where(Import.id == import_id, Import.business_id == business_id)
        )
    ).scalar_one_or_none()
    if imp is None:
        raise ImportFlowError("import not found")
    if imp.status != "previewed":
        raise ImportFlowError(f"import status {imp.status} hai; sirf previewed commit ho sakta hai")
    if imp.type == "orders":
        raise ImportFlowError(
            "orders import is release me nahi hai; "
            "master, invoices aur transactions commit hote hain"
        )
    rows = list(
        (
            await session.execute(
                select(ImportRow).where(ImportRow.import_id == imp.id).order_by(ImportRow.row_index)
            )
        )
        .scalars()
        .all()
    )
    shops = list(
        (await session.execute(select(Shop).where(Shop.business_id == business_id)))
        .scalars()
        .all()
    )
    by_ext, by_name = _existing_maps(shops)
    existing_invoices = {
        (sid, _invoice_key(no))
        for sid, no in (
            await session.execute(
                select(Invoice.shop_id, Invoice.invoice_no).where(
                    Invoice.business_id == business_id
                )
            )
        ).all()
    }
    existing_tx_rows = (
        await session.execute(
            select(Transaction).where(Transaction.business_id == business_id)
        )
    ).scalars().all()
    existing_tx_ext = {
        str(tx.external_id) for tx in existing_tx_rows if tx.external_id
    }
    existing_tx_keys = {
        _tx_key(
            tx.shop_id,
            tx.transaction_date.isoformat() if tx.transaction_date else "",
            _amount_to_paise(tx.amount),
            tx.invoice_no,
        )
        for tx in existing_tx_rows
        if tx.direction == "credit"
    }
    file_shops: dict[tuple[str, str], Shop] = {}
    imported_shops = 0
    imported_invoices = 0
    imported_transactions = 0
    updated_shop_ids: set[str] = set()
    transaction_shop_ids: set[str] = set()
    skipped_rows = 0
    errors: list[dict] = []

    def find_shop(parsed: dict) -> Shop | None:
        ext = parsed.get("external_id")
        if ext:
            shop = by_ext.get(("ext", str(ext)))
            if shop is not None:
                return shop
        name = parsed.get("shop_name")
        if name:
            return by_name.get(("name", str(name).strip().lower()))
        return None

    for row in rows:
        if row.status != "valid" or not row.parsed_json:
            if row.status == "invalid":
                errors.append({"row_index": row.row_index, "message": row.error_message or ""})
            continue
        parsed = dict(row.parsed_json)
        entity_type = parsed.get("_entity_type", imp.type)
        if entity_type not in ("master", "invoices", "transactions"):
            skipped_rows += 1
            row.status = "skipped"
            continue
        key = _shop_identity(parsed)
        file_key = tuple(parsed.get("_shop_key") or key)
        shop = file_shops.get(file_key) or find_shop(parsed)
        if shop is None and entity_type == "transactions":
            skipped_rows += 1
            row.status = "skipped"
            continue
        if shop is None:
            shop = Shop(
                business_id=business_id,
                name=parsed["shop_name"],
                phone=parsed.get("phone"),
                whatsapp_number=parsed.get("whatsapp_number"),
                email=parsed.get("email"),
                credit_limit=parsed.get("credit_limit"),
                external_id=parsed.get("external_id"),
                language_pref="hinglish",
                responsiveness=0.5,
            )
            session.add(shop)
            await session.flush()
            if shop.external_id:
                by_ext[("ext", str(shop.external_id))] = shop
            by_ext[key] = shop
            by_name.setdefault(("name", shop.name.strip().lower()), shop)
            imported_shops += 1
        elif entity_type != "transactions":
            changed = False
            for field_name in (
                "phone", "whatsapp_number", "email", "credit_limit", "external_id"
            ):
                value = parsed.get(field_name)
                if value is not None and getattr(shop, field_name) != value:
                    setattr(shop, field_name, value)
                    changed = True
            if changed or entity_type == "master":
                updated_shop_ids.add(shop.id)
            if shop.external_id:
                by_ext[("ext", str(shop.external_id))] = shop
            by_name.setdefault(("name", shop.name.strip().lower()), shop)
        file_shops[file_key] = shop

        if entity_type == "master":
            row.entity_type = "shop"
            row.entity_id = shop.id
            row.status = "committed"
            continue
        if entity_type == "transactions":
            if parsed.get("_existing_transaction"):
                skipped_rows += 1
                row.status = "skipped"
                continue
            ext_val = parsed.get("external_id")
            tx_key_no = None
            duplicate = False
            if ext_val:
                if str(ext_val) in existing_tx_ext:
                    duplicate = True
            else:
                tx_key_no = _tx_key(
                    shop.id,
                    parsed.get("transaction_date"),
                    parsed.get("amount_paise"),
                    parsed.get("invoice_no"),
                )
                duplicate = tx_key_no in existing_tx_keys
            if duplicate:
                skipped_rows += 1
                row.status = "skipped"
                continue
            amount_paise = int(parsed["amount_paise"])
            tx = Transaction(
                business_id=business_id,
                shop_id=shop.id,
                transaction_date=date.fromisoformat(parsed["transaction_date"]),
                amount=(Decimal(amount_paise) / Decimal(100)),
                mode=parsed.get("method") or parsed.get("mode"),
                method=parsed.get("method"),
                raw_method=parsed.get("raw_method") or parsed.get("mode"),
                direction="credit",
                external_id=str(ext_val) if ext_val else None,
                source="import",
                reference=parsed.get("reference"),
                invoice_no=parsed.get("invoice_no"),
                notes=parsed.get("notes"),
                created_at=utcnow(),
            )
            session.add(tx)
            await session.flush()
            if ext_val:
                existing_tx_ext.add(str(ext_val))
            if tx_key_no is not None:
                existing_tx_keys.add(tx_key_no)
            transaction_shop_ids.add(shop.id)
            imported_transactions += 1
            row.entity_type = "transaction"
            row.entity_id = tx.id
            row.status = "committed"
            continue
        invoice_no = str(parsed["invoice_no"]).strip()
        if parsed.get("_existing_invoice"):
            skipped_rows += 1
            row.status = "skipped"
            continue
        pair = (shop.id, _invoice_key(invoice_no))
        if pair in existing_invoices:
            skipped_rows += 1
            row.status = "skipped"
            continue
        inv = Invoice(
            business_id=business_id,
            shop_id=shop.id,
            invoice_no=invoice_no,
            amount_paise=int(parsed["amount_paise"]),
            due_date=date.fromisoformat(parsed["due_date"]),
            status="open",
        )
        session.add(inv)
        await session.flush()
        existing_invoices.add(pair)
        imported_invoices += 1
        row.entity_type = "invoice"
        row.entity_id = inv.id
        row.status = "committed"

    score_counts = {"Reliable": 0, "Okay": 0, "Risky": 0, "New": 0}
    for shop_id in sorted(transaction_shop_ids):
        score = await recompute_shop_score(session, shop_id)
        label = str(score.get("label") or "New")
        score_counts[label if label in score_counts else "New"] += 1
    scores_updated = sum(score_counts.values())
    scores_summary = None
    if scores_updated:
        parts = [
            f"{score_counts[name]} {name}"
            for name in ("Reliable", "Okay", "Risky")
        ]
        if score_counts["New"]:
            parts.append(f"{score_counts['New']} New")
        scores_summary = f"Scores updated for {scores_updated} shops: " + ", ".join(parts)
    result = {
        "imported_shops": imported_shops,
        "imported_invoices": imported_invoices,
        "imported_transactions": imported_transactions,
        "updated_shops": len(updated_shop_ids),
        "skipped_rows": skipped_rows,
        "errors": errors,
        "scores_updated": scores_updated,
        "scores_summary": scores_summary,
    }
    imp.status = "committed"
    imp.committed_at = utcnow()
    summary = dict(imp.summary_json or {})
    summary["commit"] = result
    imp.summary_json = summary
    await session.flush()
    return result


async def cancel_import(session: AsyncSession, business_id: str, import_id: str) -> dict:
    imp = (
        await session.execute(
            select(Import).where(Import.id == import_id, Import.business_id == business_id)
        )
    ).scalar_one_or_none()
    if imp is None:
        raise ImportFlowError("import not found")
    if imp.status == "committed":
        raise ImportFlowError("committed import cancel nahi ho sakta")
    if imp.status != "cancelled":
        imp.status = "cancelled"
        await session.flush()
    return {"ok": True}


async def list_imports(session: AsyncSession, business_id: str, limit: int = 20) -> list[dict]:
    limit = max(1, min(int(limit), 100))
    rows = list(
        (
            await session.execute(
                select(Import)
                .where(Import.business_id == business_id)
                .order_by(Import.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "import_id": imp.id,
            "type": imp.type,
            "file_name": imp.file_name,
            "status": imp.status,
            "created_at": imp.created_at.isoformat(),
            "summary": imp.summary_json or {},
        }
        for imp in rows
    ]


async def import_rows(
    session: AsyncSession, business_id: str, rows: list[dict[str, Any]]
) -> dict:
    """Legacy entrypoint kept for CLI/back-compat: rows already keyed by canonical fields."""
    raise ImportFlowError("Use preview_import/commit_import for new imports")


if __name__ == "__main__":  # pragma: no cover
    import asyncio
    import sys

    from app.config import get_settings
    from app.models.db import session_scope

    async def _main() -> None:
        settings = get_settings()
        path = Path(sys.argv[1])
        async with session_scope() as s:
            res = await preview_import(
                s,
                settings.business_id,
                filename=path.name,
                data=path.read_bytes(),
                import_type=sys.argv[2] if len(sys.argv) > 2 else "invoices",
                file_path=str(path),
            )
        print(json.dumps(res, indent=2, ensure_ascii=False))

    asyncio.run(_main())
