"""Owner bot import flow: file upload -> preview card -> confirm/cancel callbacks."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app.channels.base import InboundMessage, action_button
from app.config import get_settings
from app.core.audit import log_audit
from app.models import AuditLog, Import
from app.models.db import session_scope
from app.services import import_storage
from app.services.ledger_import import detect_import_type, record_failed_import

TYPE_CHOICES = {
    "1": "master",
    "2": "invoices",
    "3": "transactions",
    "4": "full",
    "master": "master",
    "shops": "master",
    "invoices": "invoices",
    "invoice": "invoices",
    "payment": "transactions",
    "transactions": "transactions",
    "orders": "orders",
    "full": "full",
}


def _int_or_none(value: str) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


async def send_owner(mcp: Any, chat_id: str, text: str, actions: list | None = None) -> None:
    kind = "buttons" if actions else "text"
    await mcp.call(
        "messaging",
        "send_outbound",
        {
            "chat_id": chat_id,
            "channel": "telegram_owner",
            "kind": kind,
            "text": text,
            "actions": actions or [],
        },
    )


def format_inr(amount: float) -> str:
    if amount >= 1_00_00_000:
        return f"₹{amount / 1_00_00_000:.1f}Cr"
    if amount >= 1_00_000:
        return f"₹{amount / 1_00_000:.1f}L"
    if amount >= 1_000:
        return f"₹{amount / 1_000:.1f}K"
    if float(amount).is_integer():
        return f"₹{int(amount)}"
    return f"₹{amount:.2f}"


async def record_failed(
    bid: str, filename: str, import_type: str, error: str, sender_id: str
) -> None:
    async with session_scope() as s:
        imp = await record_failed_import(
            s,
            bid,
            filename=filename or "upload",
            import_type=import_type,
            error_message=error,
            uploaded_by_telegram_id=_int_or_none(sender_id),
        )
        await log_audit(
            s,
            bid,
            "import.failed",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="import",
            entity_id=imp.id,
            details={"error": error[:500]},
        )


def render_preview_card(filename: str, preview: dict) -> str:
    issues = preview.get("errors") or []
    if issues:
        shown = []
        for item in issues[:3]:
            msg = str(item.get("message", "")).strip()
            shown.append(f"Row {item.get('row_index')}: {msg}")
        issue_text = "; ".join(shown)
        if len(issues) > 3:
            issue_text += f" (+{len(issues) - 3} more)"
        issue_line = f"⚠️ {preview.get('error_count', len(issues))} issues ({issue_text})"
    else:
        issue_line = "✅ 0 issues"
    dup = preview.get("duplicates") or {}
    totals = preview.get("totals") or {}
    tx = preview.get("transactions") or {}
    lines = [
        f"Import preview — {filename}",
        f"✅ {preview.get('valid_count', 0)} valid rows",
        issue_line,
    ]
    lines.extend(str(w) for w in (preview.get("warnings") or []) if str(w).strip())
    tx_total = int(tx.get("total", totals.get("transactions_total", 0)) or 0)
    if tx_total:
        tx_new = int(tx.get("new", totals.get("transactions_new", 0)) or 0)
        tx_existing = int(tx.get("existing", totals.get("transactions_existing", 0)) or 0)
        shops_affected = int(tx.get("shops_affected", totals.get("shops_affected", 0)) or 0)
        if tx_existing:
            lines.append(
                f"transactions: {tx_total} total, {tx_new} new, "
                f"{tx_existing} already imported (skip)"
            )
        else:
            lines.append(
                f"transactions: {tx_total} valid, {preview.get('error_count', 0)} issues, "
                f"{shops_affected} shops affected"
            )
    lines.extend(
        [
            f"🔁 {dup.get('shops_existing', 0)} shops exist → will update contacts",
            (
                f"💰 Total outstanding {format_inr(float(totals.get('outstanding', 0)))} "
                f"across {totals.get('shops', 0)} shops"
            ),
            f"📋 New shops: {totals.get('new_shops', 0)}",
        ]
    )
    if dup.get("invoices_existing"):
        lines.append(f"🧾 {dup.get('invoices_existing')} invoices already exist → skip")
    if dup.get("transactions_existing") and not tx_existing:
        lines.append(f"💳 {dup.get('transactions_existing')} transactions already exist → skip")
    return "\n".join(lines)


async def preview_and_show(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    file_id: str,
    import_type: str,
    filename: str,
) -> dict:
    res = await mcp.call(
        "imports",
        "preview_import",
        {
            "file_id": file_id,
            "type": import_type,
            "uploaded_by": _int_or_none(sender_id),
        },
    )
    if not res.get("ok"):
        error = res.get("error", "preview failed")
        await send_owner(mcp, chat_id, f"Import preview nahi bana: {error}")
        return {"ok": False, "error": error}
    import_id = res["import_id"]
    card = render_preview_card(filename, res)
    actions = [
        action_button("Confirm Import", "import_confirm", import_id),
        action_button("Download errors CSV", "import_errors_csv", import_id),
        action_button("Cancel", "import_cancel", import_id),
    ]
    await send_owner(mcp, chat_id, card, actions)
    async with session_scope() as s:
        await log_audit(
            s,
            bid,
            "import.previewed",
            actor_type="owner",
            actor_id=sender_id,
            entity_type="import",
            entity_id=import_id,
            details={"type": import_type, "valid": res.get("valid_count")},
        )
    return {"ok": True, **res}


async def handle_owner_document(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    inbound: InboundMessage,
) -> dict:
    settings = get_settings()
    doc = inbound.attachments[0] if inbound.attachments else {}
    if not isinstance(doc, dict) or not doc.get("file_id"):
        await send_owner(mcp, chat_id, "Sirf document (XLSX/CSV) bhejein.")
        return {"ok": False, "error": "no document"}
    filename = str(doc.get("file_name") or "upload.xlsx")
    if doc.get("_too_large"):
        error = (
            f"File {settings.import_max_mb} MB se badi hai. Chhota file bhejein."
        )
        await record_failed(bid, filename, "master", error, sender_id)
        await send_owner(mcp, chat_id, error)
        return {"ok": False, "error": error}
    if doc.get("_download_error"):
        error = "File download nahi ho payi. Kripya dobara bhejein."
        await record_failed(bid, filename, "master", error, sender_id)
        await send_owner(mcp, chat_id, error)
        return {"ok": False, "error": error}
    data = doc.get("_data")
    if not isinstance(data, (bytes, bytearray)):
        await send_owner(mcp, chat_id, "Sirf document (XLSX/CSV) bhejein.")
        return {"ok": False, "error": "no document data"}

    await send_owner(mcp, chat_id, "File mila. Parse kar raha hoon...")
    try:
        staged = import_storage.stage_upload(settings, bid, filename, bytes(data))
    except import_storage.UploadRejected as exc:
        error = str(exc)
        await record_failed(bid, filename, "master", error, sender_id)
        await send_owner(mcp, chat_id, error)
        return {"ok": False, "error": error}
    except Exception as exc:  # noqa: BLE001
        error = f"File save nahi ho payi: {exc}"
        await record_failed(bid, filename, "master", error, sender_id)
        await send_owner(mcp, chat_id, error)
        return {"ok": False, "error": error}

    file_id = staged["file_id"]
    staged_name = staged["file_name"]
    try:
        detected, confidence = detect_import_type(staged_name, bytes(data))
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
        await record_failed(bid, staged_name, "master", error, sender_id)
        await send_owner(mcp, chat_id, error)
        return {"ok": False, "error": error}

    if confidence < 0.6:
        async with session_scope() as s:
            s.add(
                AuditLog(
                    business_id=bid,
                    actor_type="owner",
                    actor_id=sender_id,
                    action="import.awaiting_type",
                    details_json={
                        "file_id": file_id,
                        "file_name": staged_name,
                        "detected": detected,
                        "confidence": confidence,
                    },
                )
            )
        await send_owner(
            mcp,
            chat_id,
            "Kya data hai?\n1) Master (shops)\n2) Invoices\n3) Payment history\n4) Full export",
        )
        return {"ok": True, "awaiting_type": True, "file_id": file_id}

    return await preview_and_show(
        mcp=mcp,
        bid=bid,
        chat_id=chat_id,
        sender_id=sender_id,
        file_id=file_id,
        import_type=detected,
        filename=staged_name,
    )


async def latest_awaiting_type(bid: str) -> dict | None:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(AuditLog)
                .where(
                    AuditLog.business_id == bid,
                    AuditLog.action.in_(("import.awaiting_type", "import.type_chosen")),
                )
                .order_by(AuditLog.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None or row.action != "import.awaiting_type":
            return None
        return dict(row.details_json or {})


async def handle_type_choice(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    pending: dict,
    import_type: str,
) -> dict:
    async with session_scope() as s:
        s.add(
            AuditLog(
                business_id=bid,
                actor_type="owner",
                actor_id=sender_id,
                action="import.type_chosen",
                details_json={"file_id": pending.get("file_id"), "type": import_type},
            )
        )
    return await preview_and_show(
        mcp=mcp,
        bid=bid,
        chat_id=chat_id,
        sender_id=sender_id,
        file_id=str(pending.get("file_id")),
        import_type=import_type,
        filename=str(pending.get("file_name") or "upload"),
    )


async def handle_import_action(
    *,
    mcp: Any,
    bid: str,
    chat_id: str,
    sender_id: str,
    action: str,
    import_id: str,
) -> dict:
    settings = get_settings()
    if action == "import_confirm":
        res = await mcp.call("imports", "commit_import", {"import_id": import_id})
        if not res.get("ok"):
            reply = f"Import commit nahi hua: {res.get('error', 'unknown error')}"
            await send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        errors = res.get("errors") or []
        reply = "\n".join(
            [
                "Import committed ✅",
                f"➕ {res.get('imported_shops', 0)} new shops",
                f"🧾 {res.get('imported_invoices', 0)} invoices",
                f"💳 {res.get('imported_transactions', 0)} transactions",
                f"🔄 {res.get('updated_shops', 0)} shops updated",
                f"⏭ {res.get('skipped_rows', 0)} rows skipped",
                f"⚠️ {len(errors)} row errors",
            ]
            + ([res["scores_summary"]] if res.get("scores_summary") else [])
            + ["Ab shops ko link karne ke liye `/link <shop name ya id>` bhejein."]
        )
        await send_owner(mcp, chat_id, reply)
        return {"ok": True, "reply": reply, **res}
    if action == "import_cancel":
        res = await mcp.call("imports", "cancel_import", {"import_id": import_id})
        reply = (
            "Import cancel kar diya gaya."
            if res.get("ok")
            else f"Cancel nahi hua: {res.get('error', 'unknown error')}"
        )
        await send_owner(mcp, chat_id, reply)
        return {"ok": bool(res.get("ok")), "reply": reply}
    if action == "import_errors_csv":
        async with session_scope() as s:
            imp = (
                await s.execute(
                    select(Import).where(Import.id == import_id, Import.business_id == bid)
                )
            ).scalar_one_or_none()
            await log_audit(
                s,
                bid,
                "import.errors_csv_requested",
                actor_type="owner",
                actor_id=sender_id,
                entity_type="import",
                entity_id=import_id,
            )
        if imp is None:
            reply = "Import nahi mila."
            await send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        url = f"{settings.public_base_url}/dev/imports/{import_id}/errors.csv"
        res = await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": chat_id,
                "channel": "telegram_owner",
                "kind": "document",
                "text": f"Errors CSV — {imp.file_name}",
                "document_url": url,
            },
        )
        if not res.get("ok"):
            reply = f"CSV bhejne me problem: {res.get('error', 'unknown error')}"
            await send_owner(mcp, chat_id, reply)
            return {"ok": False, "reply": reply}
        return {"ok": True, "document_url": url}
    return {"ok": False, "error": "unknown import action"}


def preview_summary_json(res: dict) -> str:
    return json.dumps(res, ensure_ascii=False, default=str)
