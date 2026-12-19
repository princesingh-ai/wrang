"""Imports MCP server — deterministic preview/commit flow over uploaded ledger files."""


from mcp.server.mcpserver import MCPServer

from app.config import get_settings
from app.models import Import
from app.models.db import session_scope
from app.services import import_storage
from app.services.ledger_import import (
    IMPORT_TYPES,
    ImportFileError,
    ImportFlowError,
    detect_type_text,
    record_failed_import,
)
from app.services.ledger_import import cancel_import as cancel_import_svc
from app.services.ledger_import import commit_import as commit_import_svc
from app.services.ledger_import import list_imports as list_imports_svc
from app.services.ledger_import import preview_import as preview_import_svc
from mcp_servers.common.db import audit
from mcp_servers.common.envelope import err, ok
from mcp_servers.common.scope import business_id

mcp = MCPServer("wrang-imports")


@mcp.tool()
async def detect_import_type(file_preview: str) -> dict:
    """Detect import type (master|invoices|transactions|orders|full) from column headers."""
    try:
        import_type, confidence = detect_type_text(file_preview)
        return ok(type=import_type, confidence=confidence)
    except Exception as exc:  # noqa: BLE001
        return err(f"detect_import_type failed: {exc}")


@mcp.tool()
async def preview_import(file_id: str, type: str, uploaded_by: int | None = None) -> dict:
    """Parse an uploaded file, validate rows, store import_rows and return a preview.

    file_id is either a staged upload id (from the owner bot upload) or an existing
    import_id to re-preview. Nothing is committed until commit_import.
    """
    if type not in IMPORT_TYPES:
        return err(f"invalid import type: {type}")
    settings = get_settings()
    bid = business_id()
    try:
        async with session_scope() as s:
            existing = None
            if len(file_id) == 16:
                existing = await s.get(Import, file_id)
                if existing is not None and existing.business_id != bid:
                    existing = None
            if existing is not None:
                res = await preview_import_svc(
                    s,
                    bid,
                    filename=existing.file_name,
                    import_type=type,
                    existing_import_id=existing.id,
                )
                await audit(
                    s, "tool.preview_import", entity_id=res["import_id"],
                    details={"type": type, "repreview": True},
                )
                return ok(**res)

            staged, orig_name = import_storage.resolve_staged_file(settings, bid, file_id)
            data = staged.read_bytes()
            try:
                res = await preview_import_svc(
                    s,
                    bid,
                    filename=orig_name,
                    data=data,
                    import_type=type,
                    uploaded_by_telegram_id=uploaded_by,
                )
            except ImportFileError as exc:
                failed = await record_failed_import(
                    s,
                    bid,
                    filename=orig_name,
                    import_type=type,
                    error_message=str(exc),
                    uploaded_by_telegram_id=uploaded_by,
                )
                target = import_storage.final_import_path(settings, bid, failed.id, orig_name)
                try:
                    import_storage.move_staged(settings, staged, target)
                    failed.file_path = str(target)
                except OSError:
                    pass
                await audit(
                    s, "tool.preview_import_failed", entity_id=failed.id,
                    details={"error": str(exc)[:500]},
                )
                return err(str(exc))
            imp = await s.get(Import, res["import_id"])
            target = import_storage.final_import_path(settings, bid, imp.id, orig_name)
            import_storage.move_staged(settings, staged, target)
            imp.file_path = str(target)
            await audit(
                s, "tool.preview_import", entity_id=imp.id,
                details={"type": type, "valid": res["valid_count"], "errors": res["error_count"]},
            )
            return ok(**res)
    except ImportFileError as exc:
        return err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return err(f"preview_import failed: {exc}")


@mcp.tool()
async def commit_import(import_id: str) -> dict:
    """Commit a previewed import: create/update shops and invoices deterministically."""
    try:
        async with session_scope() as s:
            res = await commit_import_svc(s, business_id(), import_id)
            await audit(s, "tool.commit_import", entity_id=import_id, details=res)
            return ok(**res)
    except (ImportFlowError, ImportFileError) as exc:
        return err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return err(f"commit_import failed: {exc}")


@mcp.tool()
async def cancel_import(import_id: str) -> dict:
    """Cancel a previewed import."""
    try:
        async with session_scope() as s:
            res = await cancel_import_svc(s, business_id(), import_id)
            await audit(s, "tool.cancel_import", entity_id=import_id)
            return ok(**res)
    except (ImportFlowError, ImportFileError) as exc:
        return err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return err(f"cancel_import failed: {exc}")


@mcp.tool()
async def list_imports(limit: int = 20) -> dict:
    """List recent imports for this business (newest first)."""
    try:
        async with session_scope() as s:
            rows = await list_imports_svc(s, business_id(), limit)
            return ok(imports=rows)
    except Exception as exc:  # noqa: BLE001
        return err(f"list_imports failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")
