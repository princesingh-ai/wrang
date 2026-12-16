from fastapi import FastAPI

from app.api.webhooks_razorpay import router as razorpay_router
from app.api.webhooks_telegram import router as telegram_router
from app.config import get_settings

settings = get_settings()
app = FastAPI(title="Wrang", version="0.1.0")
app.include_router(telegram_router)
app.include_router(razorpay_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.env}
