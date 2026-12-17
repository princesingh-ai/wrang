from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.webhooks_razorpay import router as razorpay_router
from app.api.webhooks_telegram import router as telegram_router
from app.config import get_settings
from app.core.scheduler import create_scheduler
from app.mcp_client import MCPClient
from app.obs.logging import setup_logging
from app.obs.sentry import init_sentry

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


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.env}
