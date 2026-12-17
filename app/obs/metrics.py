"""Prometheus metrics registered once for the app and MCP subprocesses."""

from prometheus_client import Counter, Gauge

TOOL_CALLS = Counter(
    "wrang_tool_calls", "MCP tool calls", ["tool", "success"]
)
LLM_CALLS = Counter(
    "wrang_llm_calls", "LLM calls", ["prompt_version", "success"]
)
WEBHOOK_EVENTS = Counter(
    "wrang_webhook_events", "Razorpay webhook outcomes", ["event_type", "outcome"]
)
UNVERIFIED_CLAIMS = Gauge("wrang_unverified_claims_gauge", "Open payment claims")
PENDING_CAMPAIGNS = Gauge("wrang_pending_campaigns_gauge", "Unexpired pending-approval campaigns")


def record_tool_call(tool: str, success: bool) -> None:
    TOOL_CALLS.labels(tool=tool, success=str(success).lower()).inc()


def record_llm_call(prompt_version: str, success: bool) -> None:
    LLM_CALLS.labels(prompt_version=prompt_version, success=str(success).lower()).inc()


def record_webhook_event(event_type: str, outcome: str) -> None:
    WEBHOOK_EVENTS.labels(event_type=event_type, outcome=outcome).inc()
