"""Channel adapter factory and outbound router."""

from typing import Any

from app.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from app.config import get_settings

_sent: list[OutboundMessage] = []
_adapters: dict[str, ChannelAdapter] = {}


class MemoryAdapter(ChannelAdapter):
    """Dev/test adapter: records outbound messages in memory."""

    def __init__(self, channel: str, business_id: str = "biz_demo") -> None:
        self.channel = channel
        self.business_id = business_id

    async def send(self, message: OutboundMessage) -> None:
        _sent.append(message)

    def parse_inbound(self, raw: dict[str, Any]) -> InboundMessage:
        return InboundMessage(
            channel=self.channel,
            business_id=raw.get("business_id", self.business_id),
            chat_id=str(raw.get("chat_id", "")),
            sender_id=str(raw.get("sender_id", raw.get("chat_id", ""))),
            role=raw.get("role", "customer"),
            text=raw.get("text", ""),
            attachments=raw.get("attachments", []),
            action=raw.get("action"),
            raw=raw,
        )


def register_adapter(channel: str, adapter: ChannelAdapter) -> None:
    _adapters[channel] = adapter


def reset_adapters() -> None:
    _adapters.clear()
    _sent.clear()


def sent_messages() -> list[OutboundMessage]:
    return list(_sent)


def get_adapter(channel: str) -> ChannelAdapter | None:
    if channel in _adapters:
        return _adapters[channel]
    try:
        from app.channels.telegram_adapter import build_telegram_adapters

        for ch, adapter in build_telegram_adapters().items():
            _adapters.setdefault(ch, adapter)
    except Exception:  # noqa: BLE001
        pass
    if channel in _adapters:
        return _adapters[channel]
    if get_settings().env == "dev":
        adapter = MemoryAdapter(channel=channel)
        _adapters[channel] = adapter
        return adapter
    return None


async def send_outbound(message: OutboundMessage) -> dict:
    adapter = get_adapter(message.channel)
    if adapter is None:
        return {"ok": False, "error": f"no adapter for channel {message.channel}"}
    try:
        message_id = await adapter.send(message)
        result: dict[str, Any] = {"ok": True}
        if message_id:
            result["message_id"] = str(message_id)
        return result
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
