"""Structured logging with JSON/text formats and an event helper."""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.config import get_settings

EVENTS_LOGGER = "wrang.events"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        event_data = getattr(record, "event_data", None)
        if isinstance(event_data, dict):
            payload["event"] = event_data.get("event", record.getMessage())
            payload["fields"] = event_data.get("fields", {})
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = f"{self.formatTime(record)} {record.levelname} {record.name} {record.getMessage()}"
        event_data = getattr(record, "event_data", None)
        if isinstance(event_data, dict):
            line += " " + json.dumps(event_data.get("fields", {}), ensure_ascii=False, default=str)
        return line


def setup_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    formatter: logging.Formatter = (
        JsonFormatter() if settings.log_format.lower() == "json" else TextFormatter()
    )
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))


def log_event(event: str, **fields: Any) -> None:
    clean = {key: value for key, value in fields.items() if value is not None}
    logging.getLogger(EVENTS_LOGGER).info(
        event, extra={"event_data": {"event": event, "fields": clean}}
    )


def log_warning(event: str, **fields: Any) -> None:
    clean = {key: value for key, value in fields.items() if value is not None}
    logging.getLogger(EVENTS_LOGGER).warning(
        event, extra={"event_data": {"event": event, "fields": clean}}
    )
