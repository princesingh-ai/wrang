"""Messaging MCP server — platform-neutral outbound send via channel factory."""

from mcp.server.mcpserver import MCPServer

from app.channels.base import OutboundMessage
from app.channels.factory import send_outbound as factory_send
from app.models.db import session_scope
from mcp_servers.common.db import audit
from mcp_servers.common.envelope import err, ok

mcp = MCPServer("wrang-messaging")


@mcp.tool()
async def send_outbound(
    chat_id: str,
    kind: str,
    text: str,
    actions: list[dict] | None = None,
    document_url: str | None = None,
    channel: str | None = None,
    edit_message_id: str | None = None,
) -> dict:
    """Send (or edit-in-place) a text/buttons/document message via the role's bot."""
    try:
        if kind not in ("text", "buttons", "document"):
            return err("kind must be text, buttons or document")
        if kind == "buttons" and not actions:
            return err("buttons message requires actions")
        if channel not in ("telegram_owner", "telegram_customer"):
            return err("channel must be telegram_owner or telegram_customer")
        msg = OutboundMessage(
            channel=channel,
            chat_id=str(chat_id),
            kind=kind,
            text=text,
            actions=actions or [],
            document_url=document_url,
            edit_message_id=str(edit_message_id) if edit_message_id else None,
        )
        result = await factory_send(msg)
        async with session_scope() as s:
            await audit(
                s,
                "tool.send_outbound",
                entity_type="chat",
                entity_id=str(chat_id),
                details={
                    "kind": kind,
                    "channel": channel,
                    "ok": result.get("ok"),
                    "edited": bool(edit_message_id),
                },
            )
        if not result.get("ok"):
            return err(result.get("error", "send failed"))
        response: dict = {"sent": True}
        if result.get("message_id"):
            response["message_id"] = result["message_id"]
        return ok(**response)
    except Exception as exc:  # noqa: BLE001
        return err(f"send_outbound failed: {exc}")


if __name__ == "__main__":
    mcp.run(transport="stdio")
