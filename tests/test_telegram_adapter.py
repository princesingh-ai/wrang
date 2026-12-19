from app.channels.base import OutboundMessage
from app.channels.telegram_adapter import TelegramAdapter


class _FakeResponse:
    content = b"xlsx-bytes"

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url: str) -> _FakeResponse:
        assert url == "https://example.test/dev/sample_ledger.xlsx?x=1"
        return _FakeResponse()


class _FakeBot:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    async def send_message(self, **kwargs):
        self.sent.append(("text", kwargs))

    async def send_document(self, **kwargs):
        self.sent.append(("doc", kwargs))


async def test_document_outbound_downloads_and_uploads_bytes(monkeypatch):
    adapter = TelegramAdapter("telegram_owner", "123:abc", "biz_demo")
    bot = _FakeBot()
    adapter._bot = bot
    monkeypatch.setattr("app.channels.telegram_adapter.AsyncClient", _FakeClient)

    await adapter.send(
        OutboundMessage(
            channel="telegram_owner",
            chat_id="1",
            kind="document",
            text="Template: sample_ledger.xlsx",
            document_url="https://example.test/dev/sample_ledger.xlsx?x=1",
        )
    )

    assert [kind for kind, _ in bot.sent] == ["text", "doc"]
    document = bot.sent[1][1]["document"]
    assert document.data == b"xlsx-bytes"
    assert document.filename == "sample_ledger.xlsx"
