"""Sarvam chat-completions client with retry and tolerant JSON parsing."""

import asyncio
import json
import re
import time

import httpx

from app.config import Settings, get_settings
from app.obs.logging import log_event
from app.obs.metrics import record_llm_call
from app.obs.sentry import set_scope_tags
from app.obs.state import set_sarvam_state
from app.obs.timing import add_llm_ms


class SarvamError(RuntimeError):
    pass


def parse_json(text: str) -> dict | None:
    """Parse the first JSON object from an LLM response; tolerate code fences."""
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


class SarvamClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        attempts: int = 3,
        prompt_version: str = "unknown",
    ) -> str:
        set_scope_tags(
            business_id=self.settings.business_id, prompt_version=prompt_version
        )
        started = time.perf_counter()
        try:
            content = await self._complete(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                attempts=attempts,
            )
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            add_llm_ms(duration_ms)
            set_sarvam_state("unreachable")
            record_llm_call(prompt_version, False)
            log_event(
                "llm_call",
                prompt_version=prompt_version,
                model=self.settings.sarvam_model,
                business_id=self.settings.business_id,
                duration_ms=duration_ms,
                success=False,
                error_class=type(exc).__name__,
                error_message=str(exc)[:500],
            )
            raise
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        add_llm_ms(duration_ms)
        set_sarvam_state("ok")
        record_llm_call(prompt_version, True)
        log_event(
            "llm_call",
            prompt_version=prompt_version,
            model=self.settings.sarvam_model,
            business_id=self.settings.business_id,
            duration_ms=duration_ms,
            success=True,
        )
        return content

    async def _complete(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        attempts: int = 3,
    ) -> str:
        if not self.settings.sarvam_api_key:
            raise SarvamError("SARVAM_API_KEY is not configured")
        payload: dict = {
            "model": self.settings.sarvam_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        reasoning = (getattr(self.settings, "sarvam_reasoning_effort", "") or "").strip()
        if reasoning:
            payload["reasoning_effort"] = reasoning
        url = self.settings.sarvam_base_url.rstrip("/") + "/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.settings.sarvam_api_key}"}
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=30) as client:
                    resp = await client.post(url, json=payload, headers=headers)
                if resp.status_code >= 500 or resp.status_code == 429:
                    raise SarvamError(f"sarvam transient {resp.status_code}")
                if resp.status_code >= 400:
                    raise SarvamError(f"sarvam error {resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            except (httpx.HTTPError, SarvamError, KeyError, IndexError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    await asyncio.sleep(0.5 * (2**attempt))
        raise SarvamError(f"sarvam failed after {attempts} attempts: {last_error}")
