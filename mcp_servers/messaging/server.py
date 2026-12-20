"""Messaging MCP server — platform-neutral outbound send via channel factory."""

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from app.channels.base import OutboundMessage
from app.channels.factory import send_outbound as factory_send
from app.models import OwnerUser
from app.models.db import session_scope
from mcp_servers.common.db import audit
from mcp_servers.common.envelope import err, ok
from mcp_servers.common.scope import business_id

mcp = MCPServer("wrang-messaging")


@mcp.tool()
async def send_outbound(
    chat_id: str,
    kind: str,
    text: str,
    actions: list[dict] | None = None,
    document_url: str | None = None,
    channel: str | None = None,
) -> dict:
    """Send a text/buttons/document message via the channel's role-specific bot."""
    try:
        if kind not in ("text", "buttons", "document"):
            return err("kind must be text, buttons or document")
        if kind == "buttons" and not actions:
            return err("buttons message requires actions")
        if channel is not None:
            if channel not in ("telegram_owner", "telegram_customer"):
                return err("channel must be telegram_owner or telegram_customer")
        else:
            channel = "telegram_customer"
            try:
                tg_id = int(str(chat_id))
            except ValueError:
                tg_id = None
            if tg_id is not None:
                async with session_scope() as s:
                    owner = (
                        await s.execute(
                            select(OwnerUser.id).where(
                                OwnerUser.business_id == business_id(),
                                OwnerUser.telegram_id == tg_id,
                            )
                        )
                    ).first()
                    if owner:
                        channel = "telegram_owner"
        msg = OutboundMessage(
            channel=channel,
            chat_id=str(chat_id),
            kind=kind,
            text=text,
            actions=actions or [],
            document_url=document_url,
        )
        result = await factory_send(msg)
        async with session_scope() as s:
            await audit(
                s,
                "tool.send_outbound",
                entity_type="chat",
                entity_id=str(chat_id),
                details={"kind": kind, "channel": channel, "ok": result.get("ok")},
            )
        if not result.get("ok"):
            return err(result.get("error", "send failed"))
        return ok(sent=True)
    except Exception as exc:  # noqa: BLE001
        return err(f"send_outbound failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")
