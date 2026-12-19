import io
import json
import logging

from app.obs.logging import EVENTS_LOGGER, JsonFormatter, log_event


def _capture() -> io.StringIO:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(EVENTS_LOGGER)
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return stream


def test_events_emit_required_json_fields():
    cases = [
        (
            "mcp_tool_call",
            {
                "tool": "get_outstanding",
                "business_id": "biz_demo",
                "duration_ms": 4.2,
                "success": True,
            },
            {"tool", "business_id", "duration_ms", "success"},
        ),
        (
            "llm_call",
            {
                "prompt_version": "v1.1",
                "model": "sarvam-105b",
                "business_id": "biz_demo",
                "duration_ms": 900.0,
                "success": True,
            },
            {"prompt_version", "model", "business_id", "duration_ms", "success"},
        ),
        (
            "razorpay_webhook",
            {
                "event_id": "evt_1",
                "event_type": "payment.captured",
                "outcome": "captured",
            },
            {"event_id", "event_type", "outcome"},
        ),
        (
            "owner_approval",
            {
                "business_id": "biz_demo",
                "campaign_id": "cmp_1",
                "action": "approve",
                "via": "button",
            },
            {"business_id", "campaign_id", "action", "via"},
        ),
        (
            "campaign_sent",
            {
                "business_id": "biz_demo",
                "campaign_id": "cmp_1",
                "target_count": 3,
                "sent_count": 2,
                "failed_count": 1,
            },
            {"business_id", "campaign_id", "target_count", "sent_count", "failed_count"},
        ),
    ]
    for event, fields, required in cases:
        stream = _capture()
        log_event(event, **fields)
        parsed = json.loads(stream.getvalue().strip())
        assert parsed["event"] == event
        assert required <= parsed["fields"].keys()
