import os


def business_id() -> str:
    """Business scope injected by the MCP client when spawning this server."""
    return os.environ.get("WRANG_BUSINESS_ID") or os.environ.get("BUSINESS_ID") or "biz_demo"
