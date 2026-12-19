"""Local file storage for uploaded import files (outside repo root, gitignored)."""

from __future__ import annotations

import secrets
import shutil
import time
from pathlib import Path

from app.config import Settings, get_settings
from app.services.ledger_import import ImportFileError

ALLOWED_EXT = (".xlsx", ".xls", ".csv")


class UploadRejected(ValueError):
    pass


def safe_filename(filename: str) -> str:
    name = Path(str(filename or "")).name.strip() or "upload"
    return "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in name)[:180]


def _root(settings: Settings) -> Path:
    return Path(settings.import_dir).resolve()


def check_upload_size(data: bytes, *, max_mb: int) -> None:
    if len(data) > int(max_mb) * 1024 * 1024:
        raise UploadRejected(
            f"File {max_mb} MB se badi hai ({len(data) / (1024 * 1024):.1f} MB). "
            "Chhota file bhejein."
        )


def stage_upload(
    settings: Settings, business_id: str, filename: str, data: bytes
) -> dict:
    check_upload_size(data, max_mb=settings.import_max_mb)
    name = safe_filename(filename)
    if not name.lower().endswith(ALLOWED_EXT):
        raise UploadRejected("Sirf XLSX, XLS ya CSV file bhejein.")
    file_id = secrets.token_hex(12)
    folder = _root(settings) / business_id / "_staging"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{file_id}__{name}"
    path.write_bytes(data)
    return {"file_id": file_id, "file_name": name, "size": len(data)}


def _staging_file(settings: Settings, business_id: str, file_id: str) -> Path | None:
    if not file_id or not all(c.isalnum() for c in file_id):
        return None
    folder = _root(settings) / business_id / "_staging"
    matches = sorted(folder.glob(f"{file_id}__*"))
    return matches[0] if matches else None


def resolve_staged_file(settings: Settings, business_id: str, file_id: str) -> tuple[Path, str]:
    path = _staging_file(settings, business_id, file_id)
    if path is None:
        raise ImportFileError("Uploaded file nahi mili. Kripya dobara bhejein.")
    name = path.name.split("__", 1)[1] if "__" in path.name else path.name
    return path, name


def final_import_path(
    settings: Settings, business_id: str, import_id: str, filename: str
) -> Path:
    folder = _root(settings) / business_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{import_id}_{safe_filename(filename)}"


def move_staged(settings: Settings, staged: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged), str(target))


def cleanup_old_imports(settings: Settings | None = None, days: int = 30) -> int:
    settings = settings or get_settings()
    root = _root(settings)
    if not root.exists():
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    for folder in sorted((p for p in root.rglob("*") if p.is_dir()), reverse=True):
        try:
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            continue
    return removed
