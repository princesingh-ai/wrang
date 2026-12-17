"""Last-known external dependency state for /health (no per-request API calls)."""

import time

_TTL_SECONDS = 300
_sarvam: tuple[str, float] | None = None


def set_sarvam_state(state: str) -> None:
    global _sarvam
    _sarvam = (state, time.monotonic())


def sarvam_state() -> str:
    if _sarvam is None or time.monotonic() - _sarvam[1] > _TTL_SECONDS:
        return "unknown"
    return _sarvam[0]


def reset_state() -> None:
    global _sarvam
    _sarvam = None
