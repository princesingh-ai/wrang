"""Eval harness: 15 customer replies -> expected P2 intent."""

import asyncio
import sys

from app.config import get_settings
from app.core.customer_handler import _classify
from app.llm.sarvam import SarvamClient

CASES: list[tuple[str, str]] = [
    ("kal tak pay kar dunga", "promise_pay"),
    ("maine aaj payment kar diya hai UTR 123", "paid_claimed"),
    ("ye invoice galat hai", "dispute_invoice"),
    ("amount zyada charge kiya hai", "dispute_amount"),
    ("aadha abhi kar dunga baaki next week", "partial_pay_offer"),
    ("discount mil jayega?", "question"),
    ("main shop owner nahi hoon", "wrong_person"),
    ("tum log fraud ho", "abusive"),
    ("hello", "other"),
    ("Monday ko transfer karunga", "promise_pay"),
    ("parso payment ho gaya", "paid_claimed"),
    ("bill match nahi kar raha", "dispute_invoice"),
    ("5000 abhi aur 5000 baad me", "partial_pay_offer"),
    ("kya mera pending clear hai?", "question"),
    ("galat number hai", "wrong_person"),
]


async def main() -> int:
    settings = get_settings()
    if not settings.sarvam_api_key:
        print("SARVAM_API_KEY not set — skipping live customer eval (15 cases loaded).")
        return 0
    llm = SarvamClient(settings)
    passed = 0
    for i, (text, expected) in enumerate(CASES, start=1):
        parsed, _ = await _classify(llm, text)
        got = parsed.get("intent")
        ok = got == expected
        passed += ok
        print(f"{i:02d} {'PASS' if ok else 'FAIL'} {text!r} -> {got} (expected {expected})")
    print(f"\n{passed}/{len(CASES)} passed")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
