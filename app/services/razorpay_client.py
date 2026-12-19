"""Razorpay test-mode REST client. No live mode in the pilot."""

import time
from uuid import uuid4

import httpx

from app.config import Settings, get_settings

RAZORPAY_BASE = "https://api.razorpay.com"


class RazorpayError(RuntimeError):
    pass


class RazorpayClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def configured(self) -> bool:
        return bool(self.settings.razorpay_key_id and self.settings.razorpay_key_secret)

    async def create_payment_link(
        self,
        *,
        amount_paise: int,
        notes: dict,
        expire_days: int | None = None,
        description: str | None = None,
    ) -> dict:
        if amount_paise <= 0:
            raise RazorpayError("amount must be positive")
        if self.settings.payment_mode == "simulator":
            token = uuid4().hex[:16]
            link_id = f"sim_{token}"
            base = self.settings.public_base_url.rstrip("/")
            return {
                "id": link_id,
                "short_url": f"{base}/dev/pay/{link_id}",
                "simulated": True,
            }
        if not self.configured():
            if self.settings.env == "dev":
                token = uuid4().hex[:16]
                return {
                    "id": f"plink_dev_{token}",
                    "short_url": f"https://rzp.io/l/dev_{token}",
                    "simulated": True,
                }
            raise RazorpayError("Razorpay keys are not configured")
        payload: dict = {
            "amount": amount_paise,
            "currency": "INR",
            "accept_partial": False,
            "notes": {k: str(v) for k, v in notes.items()},
        }
        if description:
            payload["description"] = description
        if expire_days:
            payload["expire_by"] = int(time.time()) + int(expire_days) * 86400
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{RAZORPAY_BASE}/v1/payment_links",
                auth=(self.settings.razorpay_key_id, self.settings.razorpay_key_secret),
                json=payload,
            )
        if resp.status_code >= 400:
            raise RazorpayError(f"razorpay error {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        return {"id": data["id"], "short_url": data["short_url"], "simulated": False}
