import base64
import hmac
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, or_, select, text

from app.api.webhooks_razorpay import router as razorpay_router
from app.api.webhooks_telegram import router as telegram_router
from app.config import get_settings
from app.core.scheduler import create_scheduler
from app.mcp_client import MCPClient
from app.models import Campaign, PaymentClaim, ProcessedWebhookEvent
from app.models.base import utcnow
from app.models.db import session_scope
from app.obs.logging import setup_logging
from app.obs.metrics import PENDING_CAMPAIGNS, UNVERIFIED_CLAIMS
from app.obs.sentry import init_sentry
from app.obs.state import sarvam_state

setup_logging()
settings = get_settings()
init_sentry(settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with MCPClient(settings.business_id) as mcp:
        scheduler = create_scheduler(mcp, settings)
        scheduler.start()
        app.state.mcp = mcp
        app.state.scheduler = scheduler
        try:
            yield
        finally:
            scheduler.shutdown(wait=False)


app = FastAPI(title="Wrang", version="0.1.0", lifespan=lifespan)
app.include_router(telegram_router)
app.include_router(razorpay_router)


async def _db_health() -> tuple[str, int]:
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
        return "ok", int(seen)
    except Exception:  # noqa: BLE001
        return "error", 0


@app.get("/health")
async def health() -> JSONResponse:
    db, seen = await _db_health()
    payload = {
        "db": db,
        "sarvam": sarvam_state(),
        "razorpay_webhook_seen_last_hour": seen,
        "business_id": settings.business_id,
    }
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
