import httpx
from aiogram import Bot

from app.channels.base import OutboundMessage
from app.channels.factory import get_adapter, send_outbound
from app.config import Settings


async def test_tests_ignore_real_env_file(monkeypatch):
    # Even if a test sets nothing, .env must not leak (tokens/keys/tunnel URL).
    settings = Settings()
    assert settings.sarvam_api_key == "test-sarvam-key"
    assert settings.telegram_owner_bot_token == "111111:TEST_OWNER_TOKEN"
    assert settings.telegram_customer_bot_token == "222222:TEST_CUSTOMER_TOKEN"
    assert settings.razorpay_key_id == "rzp_test_dummy"
    assert settings.razorpay_key_secret == "test-razorpay-secret"
    assert settings.public_base_url == "https://test.example"


async def test_send_paths_never_touch_network(
    mcp_client, isolated_test_env, monkeypatch
):
    async def fail_network(*args, **kwargs):
        raise AssertionError("outbound network call attempted in tests")

    monkeypatch.setattr(httpx.AsyncClient, "send", fail_network)
    monkeypatch.setattr(Bot, "send_message", fail_network)

    # Direct factory path uses the injected FakeChannelAdapter.
    adapter = get_adapter("telegram_customer")
    assert adapter is isolated_test_env["telegram_customer"]
    direct = await send_outbound(
        OutboundMessage(
            channel="telegram_customer",
            chat_id="900000001",
            kind="text",
            text="direct guard",
        )
    )
    assert direct["ok"] is True
    assert isolated_test_env["telegram_customer"].sent[-1].text == "direct guard"

    # Representative MCP send path (subprocess gets cleared dummy tokens -> memory).
    async with mcp_client() as mcp:
        sent = await mcp.call(
            "messaging",
            "send_outbound",
            {
                "chat_id": "900000001",
                "channel": "telegram_customer",
                "kind": "text",
                "text": "mcp guard",
            },
        )
    assert sent["ok"] is True, sent
