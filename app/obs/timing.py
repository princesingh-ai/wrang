"""Per-turn latency telemetry (mcp/llm/db/turn) and recent summary."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from app.obs.logging import log_event


@dataclass
class TurnTiming:
    mcp_ms: float = 0.0
    llm_ms: float = 0.0
    db_ms: float = 0.0
    _db_stack: list[float] = field(default_factory=list)


_current: ContextVar[TurnTiming | None] = ContextVar("wrang_turn_timing", default=None)
_recent: deque[dict[str, Any]] = deque(maxlen=100)


@contextmanager
def turn_timing() -> Iterator[TurnTiming]:
    timing = TurnTiming()
    token = _current.set(timing)
    try:
        yield timing
    finally:
        _current.reset(token)


def _timing() -> TurnTiming | None:
    return _current.get()


def add_mcp_ms(duration_ms: float) -> None:
    timing = _timing()
    if timing is not None:
        timing.mcp_ms += duration_ms


def add_llm_ms(duration_ms: float) -> None:
    timing = _timing()
    if timing is not None:
        timing.llm_ms += duration_ms


def begin_db_query() -> None:
    timing = _timing()
    if timing is not None:
        timing._db_stack.append(time.perf_counter())


def end_db_query() -> None:
    timing = _timing()
    if timing is not None and timing._db_stack:
        started = timing._db_stack.pop()
        timing.db_ms += (time.perf_counter() - started) * 1000


def record_owner_turn(
    *,
    update_id: Any = None,
    chat_id: Any = None,
    tool_calls: int = 0,
    used_fast_path: bool = False,
    mcp_ms: float = 0.0,
    llm_ms: float = 0.0,
    db_ms: float = 0.0,
    turn_ms: float = 0.0,
    outcome: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "update_id": update_id,
        "chat_id": chat_id,
        "tool_calls": int(tool_calls),
        "used_fast_path": bool(used_fast_path),
        "mcp_ms": round(mcp_ms, 2),
        "llm_ms": round(llm_ms, 2),
        "db_ms": round(db_ms, 2),
        "turn_ms": round(turn_ms, 2),
    }
    if outcome:
        row["outcome"] = outcome
    _recent.append(row)
    log_event("owner_turn_timing", **row)
    return row


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def recent_latency_summary(limit: int = 10) -> str:
    rows = list(_recent)[-limit:]
    if not rows:
        return "Latency telemetry: abhi koi turn record nahi hua."
    turns = [float(r.get("turn_ms") or 0) for r in rows]
    mcp = [float(r.get("mcp_ms") or 0) for r in rows]
    llm = [float(r.get("llm_ms") or 0) for r in rows]
    fast = sum(1 for r in rows if r.get("used_fast_path"))
    lines = [
        f"Latency (last {len(rows)} turns): p95={_p95(turns):.0f}ms "
        f"avg={sum(turns) / len(turns):.0f}ms",
        f"mcp p95={_p95(mcp):.0f}ms | llm p95={_p95(llm):.0f}ms | "
        f"fast-path {fast}/{len(rows)}",
    ]
    for row in rows[-5:]:
        lines.append(
            f"- turn={row.get('turn_ms')}ms mcp={row.get('mcp_ms')}ms "
            f"llm={row.get('llm_ms')}ms db={row.get('db_ms')}ms "
            f"tools={row.get('tool_calls')} fast={row.get('used_fast_path')}"
        )
    return "\n".join(lines)


def reset_turn_timings() -> None:
    _recent.clear()
