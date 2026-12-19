# ruff: noqa: E402
"""Local Mac pilot preflight: host DB URL/connectivity, port 5432, and /health."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings

HEALTH_URL = "http://localhost:8000/health"
EDB_POSTGRES = "/Library/PostgreSQL/18/bin/postgres"

FIX_COMMANDS = """\
  grep -nE '^(POSTGRES|DATABASE_URL)' .env
  docker compose config | grep -A3 DATABASE_URL
  sudo lsof -nP -iTCP:5432 -sTCP:LISTEN
  docker compose up -d --build
  uv run alembic upgrade head
  uv run python -m scripts.seed
  curl -i http://localhost:8000/health
"""


def _display(url: URL) -> str:
    return f"host={url.host} port={url.port} database={url.database} user={url.username}"


def _port_5432_report() -> tuple[bool, str]:
    lines: list[str] = []
    if shutil.which("lsof"):
        proc = subprocess.run(
            ["lsof", "-nP", "-iTCP:5432", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            check=False,
        )
        lines = [line.strip() for line in proc.stdout.splitlines()[1:] if line.strip()]
    ps = subprocess.run(["ps", "aux"], capture_output=True, text=True, check=False)
    edb_running = EDB_POSTGRES in ps.stdout
    if lines or edb_running:
        detail = lines[0] if lines else f"process {EDB_POSTGRES}"
        return True, detail
    return False, "nothing listening on 5432"


def check_host_url(url: URL) -> tuple[bool, str]:
    if url.get_backend_name() != "postgresql":
        return True, f"non-Postgres DATABASE_URL ({url.drivername}), skipping port check"
    shown = _display(url)
    if url.port == 5433:
        return True, f"DATABASE_URL uses host port 5433 ({shown})"
    if url.port == 5432:
        return False, (
            f"DATABASE_URL uses host port 5432 ({shown}); on macOS EDB PostgreSQL 18 at "
            f"{EDB_POSTGRES} often occupies 5432. Host commands must use localhost:5433; "
            "the app container overrides to db:5432."
        )
    return False, f"DATABASE_URL port is {url.port}, expected 5433 ({shown})"


async def check_connectivity(database_url: str) -> tuple[bool, str]:
    engine = create_async_engine(database_url)

    async def probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(probe(), timeout=8)
        return True, "connected"
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, TimeoutError):
            return False, "TimeoutError: connection timed out after 8s"
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        await engine.dispose()


def check_health() -> tuple[bool, str]:
    try:
        res = httpx.get(HEALTH_URL, timeout=5)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    try:
        body = res.json()
    except ValueError:
        return False, f"HTTP {res.status_code} non-JSON body: {res.text[:120]!r}"
    if res.status_code == 200 and body.get("db") == "ok":
        return True, json.dumps(body)
    return False, f"HTTP {res.status_code} {json.dumps(body)}"


async def main() -> int:
    settings = get_settings()
    url = make_url(settings.database_url)
    failed = False

    occupied, occupied_detail = _port_5432_report()
    if occupied:
        print(f"[info] port 5432 is occupied (expected on macOS EDB): {occupied_detail}")
    else:
        print("[ok] port 5432 is free")

    url_ok, url_message = check_host_url(url)
    print(f"[{'ok' if url_ok else 'FAIL'}] host DATABASE_URL: {url_message}")
    failed |= not url_ok

    if url_ok:
        db_ok, db_message = await check_connectivity(settings.database_url)
        print(f"[{'ok' if db_ok else 'FAIL'}] host DB connection: {db_message}")
        failed |= not db_ok
        if not db_ok and "password authentication failed" in db_message:
            print(
                "[hint] Auth failed. Host commands must use localhost:5433 and a password "
                "matching POSTGRES_PASSWORD (default wrang); port 5432 is likely EDB PostgreSQL 18."
            )
        if not db_ok:
            print(
                "[hint] Check host/port/password in .env; percent-encode @ as %40 or "
                "< > as %3C/%3E in the password."
            )

    health_ok, health_message = check_health()
    print(f"[{'ok' if health_ok else 'FAIL'}] {HEALTH_URL}: {health_message}")
    failed |= not health_ok

    if failed:
        print("\nActionable fixes:")
        print(FIX_COMMANDS, end="")
        print(
            "[note] The app container must use db:5432 on the Docker network; host tools "
            "use localhost:5433. Do not stop the host EDB PostgreSQL 18 process."
        )
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
