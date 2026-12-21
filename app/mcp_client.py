"""MCP client for Wrang tool servers. Core code talks to tools only through this."""

import asyncio
import json
import os
import sys
import time
import traceback
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.config import get_settings
from app.obs.logging import log_event, log_warning
from app.obs.metrics import record_tool_call
from app.obs.timing import add_mcp_ms

ROOT = Path(__file__).resolve().parent.parent
_last_mcp_error: dict[str, Any] | None = None


def last_mcp_error() -> dict[str, Any] | None:
    """Most recent failed MCP tool call (for /health diagnostics)."""
    return dict(_last_mcp_error) if _last_mcp_error else None


def _args_summary(args: dict[str, Any]) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(args)
    return text[:300]

SERVERS: dict[str, str] = {
    "ledger": "mcp_servers.ledger.server",
    "campaigns": "mcp_servers.campaigns.server",
    "payments": "mcp_servers.payments.server",
    "messaging": "mcp_servers.messaging.server",
    "imports": "mcp_servers.imports.server",
}

ALLOWED_TOOLS: dict[str, set[str]] = {
    "ledger": {
        "find_shop",
        "get_outstanding",
        "get_shop_score",
        "get_business_summary",
        "get_shop_link",
        "score_override",
        "score_reset",
    },
    "campaigns": {
        "plan_collection_campaign",
        "draft_campaign",
        "send_campaign",
        "get_campaign_status",
        "get_pending_campaigns",
    },
    "payments": {
        "create_payment_link",
        "record_payment_claim",
        "get_payment_status",
        "get_unverified_claims",
        "allocate_payment",
        "mark_payment_reversed",
    },
    "messaging": {"send_outbound"},
    "imports": {
        "detect_import_type",
        "preview_import",
        "commit_import",
        "cancel_import",
        "list_imports",
    },
}

TOOL_CATALOG: dict[str, str] = {
    "find_shop": "ledger.find_shop(query)",
    "get_outstanding": "ledger.get_outstanding(shop_id?, min_days_overdue?, limit?)",
    "get_shop_score": "ledger.get_shop_score(shop_id)",
    "get_business_summary": "ledger.get_business_summary()",
    "get_shop_link": "ledger.get_shop_link(shop_id)",
    "plan_collection_campaign": ("campaigns.plan_collection_campaign(target_amount, segment?)"),
    "draft_campaign": "campaigns.draft_campaign(shop_ids[], terms)",
    "send_campaign": "campaigns.send_campaign(campaign_id)",
    "get_campaign_status": "campaigns.get_campaign_status(campaign_id)",
    "get_pending_campaigns": "campaigns.get_pending_campaigns()",
    "create_payment_link": "payments.create_payment_link(invoice_ids[], amount, expire_days?)",
    "record_payment_claim": "payments.record_payment_claim(shop_id, invoice_id, amount, ...)",
    "get_payment_status": "payments.get_payment_status(invoice_id)",
    "get_unverified_claims": "payments.get_unverified_claims()",
    "allocate_payment": "payments.allocate_payment(payment_id, invoice_ids[])",
    "mark_payment_reversed": "payments.mark_payment_reversed(payment_id, reason)",
    "detect_import_type": "imports.detect_import_type(file_preview)",
    "preview_import": "imports.preview_import(file_id, type)",
    "commit_import": "imports.commit_import(import_id)",
    "cancel_import": "imports.cancel_import(import_id)",
    "list_imports": "imports.list_imports(limit?)",
}


class MCPClient:
    def __init__(
        self,
        business_id: str,
        database_url: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.business_id = business_id
        self.database_url = database_url
        self.extra_env = extra_env or {}
        self._stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, server: str) -> asyncio.Lock:
        lock = self._locks.get(server)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[server] = lock
        return lock

    async def __aenter__(self) -> "MCPClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self._sessions.clear()

    async def warm(self) -> None:
        """Open stdio sessions in the owner task so they can be closed from it."""
        for server in SERVERS:
            try:
                async with self._lock(server):
                    await self._session(server)
            except Exception as exc:  # noqa: BLE001
                log_event(
                    "mcp_warm_failed",
                    server=server,
                    business_id=self.business_id,
                    error_class=type(exc).__name__,
                    error_message=str(exc)[:500],
                )

    async def _session(self, server: str) -> ClientSession:
        if server in self._sessions:
            return self._sessions[server]
        if self._stack is None:
            self._stack = AsyncExitStack()
            await self._stack.__aenter__()
        settings = get_settings()
        env = dict(os.environ)
        env.update(
            {
                "ENV": settings.env,
                "PRODUCT_NAME": settings.product_name,
                "DATABASE_URL": self.database_url or settings.database_url,
                "BUSINESS_ID": self.business_id,
                "WRANG_BUSINESS_ID": self.business_id,
                "BUSINESS_NAME": settings.business_name,
                "SARVAM_API_KEY": settings.sarvam_api_key,
                "SARVAM_MODEL": settings.sarvam_model,
                "SARVAM_BASE_URL": settings.sarvam_base_url,
                "TELEGRAM_OWNER_BOT_TOKEN": settings.telegram_owner_bot_token,
                "TELEGRAM_CUSTOMER_BOT_TOKEN": settings.telegram_customer_bot_token,
                "TELEGRAM_WEBHOOK_SECRET": settings.telegram_webhook_secret,
                "OWNER_TELEGRAM_IDS": ",".join(str(x) for x in settings.owner_telegram_ids),
                "RAZORPAY_KEY_ID": settings.razorpay_key_id,
                "RAZORPAY_KEY_SECRET": settings.razorpay_key_secret,
                "RAZORPAY_WEBHOOK_SECRET": settings.razorpay_webhook_secret,
                "RAZORPAY_TEST_MODE": str(settings.razorpay_test_mode).lower(),
                "DAILY_SUMMARY_HOUR_IST": str(settings.daily_summary_hour_ist),
                "CUSTOMER_BOT_USERNAME": settings.customer_bot_username,
                "IMPORT_MAX_MB": str(settings.import_max_mb),
                "IMPORT_TOKEN_TTL_DAYS": str(settings.import_token_ttl_days),
                "IMPORT_DIR": settings.import_dir,
                "PYTHONPATH": str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
            }
        )
        env.update(self.extra_env)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", SERVERS[server]],
            env=env,
            cwd=str(ROOT),
        )
        read, write = await self._stack.enter_async_context(stdio_client(params))
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._sessions[server] = session
        return session

    async def call(self, server: str, tool: str, args: dict | None = None) -> dict:
        global _last_mcp_error
        args = args or {}
        started = time.perf_counter()
        error_class = None
        error_message = None
        tb = None
        if tool not in ALLOWED_TOOLS.get(server, set()):
            result: dict = {"ok": False, "error": f"unknown tool {server}.{tool}"}
            error_message = result["error"]
        else:
            try:
                async with self._lock(server):
                    session = await self._session(server)
                    try:
                        result = _extract_result(await session.call_tool(tool, args))
                    except Exception:
                        # Drop the dead session so the next call reconnects cleanly.
                        self._sessions.pop(server, None)
                        raise
                if not result.get("ok"):
                    error_class = error_class or "ToolError"
                    error_message = str(result.get("error") or "tool returned ok=false")
            except Exception as exc:  # noqa: BLE001
                error_class = type(exc).__name__
                error_message = str(exc)[:500]
                tb = traceback.format_exc()
                result = {"ok": False, "error": f"tool call failed: {exc}"}
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        add_mcp_ms(duration_ms)
        ok = bool(result.get("ok"))
        record_tool_call(tool, ok)
        fields: dict[str, Any] = {
            "server": server,
            "tool": tool,
            "business_id": self.business_id,
            "args_summary": _args_summary(args),
            "shop_id": args.get("shop_id"),
            "campaign_id": args.get("campaign_id"),
            "duration_ms": duration_ms,
            "success": ok,
            "error_class": error_class,
            "error_message": error_message,
            "traceback": tb,
        }
        if ok:
            log_event("mcp_tool_call", **fields)
        else:
            _last_mcp_error = {
                "server": server,
                "tool": tool,
                "args_summary": fields["args_summary"],
                "error_class": error_class,
                "error_message": error_message,
                "at_epoch": time.time(),
            }
            log_warning("mcp_tool_call", **fields)
        return result


def _extract_result(result: Any) -> dict:
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # MCP 2.x wraps non-object or generic results under {"result": ...} when needed.
        if "ok" in structured:
            return structured
        if isinstance(structured.get("result"), dict):
            return structured["result"]
    content = getattr(result, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {"ok": False, "error": text}
    return {"ok": False, "error": "empty tool result"}
