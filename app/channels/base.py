"""Frozen channel interface. Platform code lives only under app/channels/."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class InboundMessage:
    channel: str
    business_id: str
    chat_id: str
    sender_id: str
    role: str
    text: str = ""
    attachments: list[Any] = field(default_factory=list)
    action: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class OutboundMessage:
    channel: str
    chat_id: str
    kind: str  # "text" | "buttons" | "document"
    text: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    document_url: str | None = None
    edit_message_id: str | None = None


def action_button(label: str, action_id: str, entity_id: str) -> dict:
    """Generic button; adapters render callback_data = action:<id>:<entity_id>."""
    return {"label": label, "id": action_id, "entity_id": entity_id}


class ChannelAdapter(ABC):
    supports_edit: bool = False

    @abstractmethod
    async def send(self, message: OutboundMessage) -> Any: ...

    @abstractmethod
    def parse_inbound(self, raw: dict[str, Any]) -> InboundMessage: ...
