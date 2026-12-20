import os

# Tests must never read the developer's real .env (tokens, keys, tunnel URL).
# app.config reads this before Settings is defined, including in MCP subprocesses.
os.environ["WRANG_ENV_FILE"] = ""

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.channels.base import ChannelAdapter, InboundMessage, OutboundMessage  # noqa: E402
from app.channels.factory import register_adapter, reset_adapters  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402
from app.core.telegram_queue import reset_telegram_queue  # noqa: E402
from app.mcp_client import MCPClient  # noqa: E402
from app.models import Base  # noqa: E402
from app.models.db import get_engine, reset_db, session_scope  # noqa: E402
from scripts.seed import seed_business  # noqa: E402

TEST_ENV = {
    "ENV": "dev",
    "PRODUCT_NAME": "Wrang",
    "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
    "SARVAM_API_KEY": "test-sarvam-key",
    "SARVAM_MODEL": "sarvam-105b",
    "SARVAM_BASE_URL": "http://127.0.0.1:1",
    "TELEGRAM_OWNER_BOT_TOKEN": "111111:TEST_OWNER_TOKEN",
    "TELEGRAM_CUSTOMER_BOT_TOKEN": "222222:TEST_CUSTOMER_TOKEN",
    "TELEGRAM_WEBHOOK_SECRET": "test-webhook-secret",
    "TELEGRAM_DEBOUNCE_SECONDS": "0.05",
    "OWNER_TELEGRAM_IDS": "12345",
    "RAZORPAY_KEY_ID": "rzp_test_dummy",
    "RAZORPAY_KEY_SECRET": "test-razorpay-secret",
    "RAZORPAY_WEBHOOK_SECRET": "whsec_test",
    "RAZORPAY_TEST_MODE": "true",
    "PAYMENT_MODE": "simulator",
    "PUBLIC_BASE_URL": "https://test.example",
    "BUSINESS_ID": "biz_demo",
    "BUSINESS_NAME": "Sharma Wholesale",
    "DAILY_SUMMARY_HOUR_IST": "9",
    "CUSTOMER_BOT_USERNAME": "wrang_customer_bot",
    "IMPORT_MAX_MB": "10",
    "IMPORT_TOKEN_TTL_DAYS": "7",
    "IMPORT_DIR": "/tmp/wrang-test-imports",
    "LOG_LEVEL": "INFO",
    "LOG_FORMAT": "text",
    "SENTRY_DSN": "",
    "METRICS_BASIC_AUTH": "",
    "BACKUP_DIR": "/tmp/wrang-test-backups",
    "BACKUP_RETAIN_DAYS": "7",
}


class FakeChannelAdapter(ChannelAdapter):
    """In-memory channel adapter; tests must never call Telegram/network."""

    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.sent: list[OutboundMessage] = []

    async def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)

    def parse_inbound(self, raw: dict) -> InboundMessage:
        return InboundMessage(
            channel=self.channel,
            business_id=raw.get("business_id", "biz_demo"),
            chat_id=str(raw.get("chat_id", "")),
            sender_id=str(raw.get("sender_id", raw.get("chat_id", ""))),
            role=raw.get("role", "owner" if "owner" in self.channel else "customer"),
            text=str(raw.get("text", "")),
        )


@pytest.fixture(autouse=True)
def isolated_test_env(monkeypatch):
    """Isolate every test from the real .env and external channels/services."""
    # Tests must never read the developer's real .env or reach Telegram/Sarvam/Razorpay.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("WRANG_ENV_FILE", "")
    for key, value in TEST_ENV.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    reset_adapters()
    reset_telegram_queue()
    adapters = {
        "telegram_owner": FakeChannelAdapter("telegram_owner"),
        "telegram_customer": FakeChannelAdapter("telegram_customer"),
    }
    for channel, adapter in adapters.items():
        register_adapter(channel, adapter)
    yield adapters
    reset_adapters()
    reset_telegram_queue()
    get_settings.cache_clear()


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
    monkeypatch.setenv("IMPORT_DIR", str(tmp_path / "imports"))
    monkeypatch.setenv("CUSTOMER_BOT_USERNAME", "wrang_customer_bot")
    get_settings.cache_clear()
    await reset_db()
    engine = get_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_scope() as s:
        # Explicit dev shop so delivery/greeting tests exercise a linked shop;
        # every other seeded shop stays NULL/unlinked like production seeding.
        await seed_business(
            s,
            "biz_demo",
            "Sharma Wholesale",
            [12345],
            dev_shop_chat_id=7000000001,
            dev_shop_name="Sharma Traders",
        )
    yield url
    await reset_db()
    get_settings.cache_clear()


@pytest.fixture
def mcp_client(db_env, isolated_test_env):
    def _make():
        # MCP servers run in subprocesses; clear dummy tokens/keys there so they use
        # the in-memory channel adapter and offline LLM fallback, never real services.
        return MCPClient(
            "biz_demo",
            database_url=db_env,
            extra_env={
                "TELEGRAM_OWNER_BOT_TOKEN": "",
                "TELEGRAM_CUSTOMER_BOT_TOKEN": "",
                "SARVAM_API_KEY": "",
            },
        )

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
