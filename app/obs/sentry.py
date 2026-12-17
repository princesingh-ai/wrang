"""Optional Sentry initialization with noise filters."""

import re
from typing import Any

import httpx
import sentry_sdk

from app.config import Settings


def _exc_from_hint(hint: dict[str, Any] | None) -> BaseException | None:
    if not hint:
        return None
    exc_info = hint.get("exc_info")
    if exc_info and len(exc_info) >= 2:
        return exc_info[1]
    return None


def before_send(event: dict[str, Any], hint: dict[str, Any] | None) -> dict[str, Any] | None:
    exc = _exc_from_hint(hint)
    message = str(event.get("message") or "")
    tags = event.get("tags") or {}
    extra = event.get("extra") or {}
    event_type = tags.get("event_type") or extra.get("event_type")
    if event_type in ("payment.failed", "razorpay.payment.failed") or "payment.failed" in message:
        return None
    if type(exc).__name__ == "SarvamError" and re.search(r"sarvam error 4\d\d", str(exc)):
        return None
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        if (
            response is not None
            and 400 <= response.status_code < 500
            and "BAD_REQUEST_ERROR" in (response.text or "")
        ):
            return None
    return event


def init_sentry(settings: Settings) -> bool:
    if not settings.sentry_dsn:
        return False
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.env,
        traces_sample_rate=0.1,
        before_send=before_send,
    )
    return True


def set_scope_tags(
    *,
    business_id: str | None = None,
    channel: str | None = None,
    prompt_version: str | None = None,
) -> None:
    if business_id is not None:
        sentry_sdk.set_tag("business_id", business_id)
    if channel is not None:
        sentry_sdk.set_tag("channel", channel)
    if prompt_version is not None:
        sentry_sdk.set_tag("prompt_version", prompt_version)
