import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import get_settings
from app.mcp_client import MCPClient
from app.models import Base
from app.models.db import get_engine, reset_db, session_scope
from scripts.seed import seed_business


@pytest_asyncio.fixture
async def db_env(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("BUSINESS_ID", "biz_demo")
    monkeypatch.setenv("BUSINESS_NAME", "Sharma Wholesale")
    monkeypatch.setenv("OWNER_TELEGRAM_IDS", "12345")
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setenv("PRODUCT_NAME", "Wrang")
    get_settings.cache_clear()
    await reset_db()
    engine = get_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_scope() as s:
        await seed_business(s, "biz_demo", "Sharma Wholesale", [12345])
    yield url
    await reset_db()
    get_settings.cache_clear()


@pytest.fixture
def mcp_client(db_env):
    def _make():
        return MCPClient("biz_demo", database_url=db_env)

    return _make


@pytest.fixture
def business_id() -> str:
    return "biz_demo"


@pytest_asyncio.fixture
async def first_open_invoice(db_env):
    async with session_scope() as s:
        from app.models import Invoice

        inv = (
            await s.execute(
                select(Invoice)
                .where(Invoice.status == "open")
                .order_by(Invoice.due_date.asc())
                .limit(1)
            )
        ).scalar_one()
        return {
            "id": inv.id,
            "shop_id": inv.shop_id,
            "invoice_no": inv.invoice_no,
            "amount_paise": inv.amount_paise,
        }
