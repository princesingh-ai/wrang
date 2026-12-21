import asyncio
import base64
import hmac
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, or_, select, text

from app.api.imports_api import router as imports_router
from app.api.webhooks_razorpay import router as razorpay_router
from app.api.webhooks_telegram import purge_old_telegram_updates, set_shared_mcp
from app.api.webhooks_telegram import router as telegram_router
from app.channels.telegram_adapter import fetch_bot_identity
from app.config import get_settings
from app.core.router import log_owner_shop_overlaps
from app.core.scheduler import create_scheduler
from app.mcp_client import MCPClient, last_mcp_error
from app.models import Campaign, PaymentClaim, ProcessedWebhookEvent
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import log_event, setup_logging
from app.obs.metrics import PENDING_CAMPAIGNS, UNVERIFIED_CLAIMS
from app.obs.sentry import init_sentry
from app.obs.state import sarvam_state
from app.services.import_storage import cleanup_old_imports

setup_logging()
settings = get_settings()
init_sentry(settings)


async def _log_telegram_bot_identities() -> None:
    settings = get_settings()
    pairs = [
        ("owner", settings.telegram_owner_bot_token.strip()),
        ("customer", settings.telegram_customer_bot_token.strip()),
    ]
    pairs = [(role, token) for role, token in pairs if token]
    if not pairs:
        return

    async def one(role: str, token: str) -> None:
        try:
            ident = await asyncio.wait_for(fetch_bot_identity(token), timeout=5)
        except Exception as exc:  # noqa: BLE001
            # Never include the exception text: httpx may put the tokenized URL in it.
            log_event(
                "telegram_bot_identity_failed",
                role=role,
                error_class=type(exc).__name__,
            )
            return
        log_event(
            "telegram_bot_identity",
            role=role,
            bot_id=ident["id"],
            username=ident["username"],
            name=ident["name"],
        )
        if not ident["username"]:
            log_event("telegram_bot_username_missing", role=role, bot_id=ident["id"])

    await asyncio.gather(*(one(role, token) for role, token in pairs))


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        removed = cleanup_old_imports(settings)
        if removed:
            log_event("imports_cleanup", removed=removed)
    except Exception as exc:  # noqa: BLE001
        log_event("imports_cleanup_failed", error=_short_error(exc))
    try:
        removed = await purge_old_telegram_updates()
        if removed:
            log_event("telegram_updates_cleanup", removed=removed)
    except Exception as exc:  # noqa: BLE001
        log_event("telegram_updates_cleanup_failed", error_class=type(exc).__name__)
    try:
        async with session_scope() as s:
            await log_owner_shop_overlaps(s, settings.business_id)
    except Exception as exc:  # noqa: BLE001
        log_event("owner_shop_overlap_check_failed", error_class=type(exc).__name__)
    try:
        await _log_telegram_bot_identities()
    except Exception as exc:  # noqa: BLE001
        log_event("telegram_bot_identity_check_failed", error_class=type(exc).__name__)
    async with MCPClient(settings.business_id) as mcp:
        await mcp.warm()
        scheduler = create_scheduler(mcp, settings)
        scheduler.start()
        app.state.mcp = mcp
        app.state.scheduler = scheduler
        set_shared_mcp(mcp)
        try:
            yield
        finally:
            set_shared_mcp(None)
            scheduler.shutdown(wait=False)


app = FastAPI(title="Wrang", version="0.1.0", lifespan=lifespan)
app.include_router(telegram_router)
app.include_router(razorpay_router)
app.include_router(imports_router)


def _short_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def _log_health_db_error(exc: Exception) -> str:
    message = _short_error(exc)
    log_event("health_db_error", error_class=type(exc).__name__, message=message)
    return message


async def _db_health() -> tuple[str, int, str | None]:
    try:
        async with session_scope() as s:
            await s.execute(text("SELECT 1"))
            since = utcnow() - timedelta(hours=1)
            seen = (
                await s.execute(
                    select(func.count())
                    .select_from(ProcessedWebhookEvent)
                    .where(ProcessedWebhookEvent.processed_at >= since)
                )
            ).scalar_one()
        return "ok", int(seen), None
    except Exception as exc:  # noqa: BLE001
        return "down", 0, _log_health_db_error(exc)


@app.get("/health")
async def health() -> JSONResponse:
    try:
        db, seen, error = await _db_health()
    except Exception as exc:  # noqa: BLE001
        db, seen, error = "down", 0, _log_health_db_error(exc)
    payload: dict[str, object] = {
        "db": db,
        "sarvam": sarvam_state(),
        "mcp_last_error": last_mcp_error(),
        "razorpay_webhook_seen_last_hour": seen,
        "business_id": settings.business_id,
    }
    if error is not None:
        payload["error"] = error
    return JSONResponse(payload, status_code=200 if db == "ok" else 503)


def _metrics_authorized(authorization: str | None) -> bool:
    expected = settings.metrics_basic_auth
    if not expected:
        return True
    if not authorization or not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization.split(" ", 1)[1]).decode()
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(decoded, expected)


async def _refresh_gauges() -> None:
    try:
        now = utcnow()
        async with session_scope() as s:
            claims = (
                await s.execute(
                    select(func.count())
                    .select_from(PaymentClaim)
                    .where(
                        PaymentClaim.business_id == settings.business_id,
                        PaymentClaim.status == "open",
                    )
                )
            ).scalar_one()
            pending = (
                await s.execute(
                    select(func.count())
                    .select_from(Campaign)
                    .where(
                        Campaign.business_id == settings.business_id,
                        Campaign.status == "pending_approval",
                        or_(Campaign.expires_at.is_(None), Campaign.expires_at > now),
                    )
                )
            ).scalar_one()
        UNVERIFIED_CLAIMS.set(int(claims))
        PENDING_CAMPAIGNS.set(int(pending))
    except Exception:  # noqa: BLE001
        pass


@app.get("/metrics")
async def metrics(request: Request) -> Response:
    if not _metrics_authorized(request.headers.get("authorization")):
        return Response(status_code=401, headers={"WWW-Authenticate": "Basic"})
    await _refresh_gauges()
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
