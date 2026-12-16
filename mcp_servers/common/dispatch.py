"""Outbound delivery bridge for servers that need to message a shop."""


async def deliver(
    channel: str,
    chat_id: int | str,
    text: str,
    *,
    kind: str = "text",
    actions: list | None = None,
    document_url: str | None = None,
) -> dict:
    try:
        from app.channels.base import OutboundMessage
        from app.channels.factory import send_outbound
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"channel layer unavailable: {exc}"}
    msg = OutboundMessage(
        channel=channel,
        chat_id=chat_id,
        kind=kind,
        text=text,
        actions=actions or [],
        document_url=document_url,
    )
    try:
        return await send_outbound(msg)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
