# Owner eval failure audit (P1 v1.1)

Diagnostic only — no eval expectations were changed.

- Fresh run: `DATABASE_URL=sqlite+aiosqlite:///<temp>/wrang_eval_v11.db uv run python scripts/eval_owner.py`
  after `uv run python -m scripts.seed`, model `sarvam-105b`, P1 v1.1 (`3427148`).
- Result: **15/20 passed**. Failures: #1, #3, #11, #14, #19.
- Actual tool calls below were captured from the same seeded setup with detailed logging
  of the failing utterances (with #9/#10 run before #11 so pending campaigns exist).
- Categories: `prompt-stale-tool`, `prompt-example-leak`, `eval-stale-expectation`,
  `prompt-real-bug`, `ambiguous`.

| # | Utterance | Expected tool+args | Actual tool+args (from run) | Error (if any) | Category |
|---|-----------|--------------------|-----------------------------|----------------|----------|
| 1 | "Kitna paisa outstanding hai?" | `get_outstanding {}` | `get_business_summary {}` | none | `ambiguous` |
| 3 | "Sharma Traders ka hisaab dikhao" | `find_shop {"query":"Sharma"}` | `find_shop {"query":"Sharma Traders"}`, `get_outstanding {"shop_id":"<id>"}`, `get_shop_score {"shop_id":"<id>"}` (one run then fell back to P5 `get_outstanding {}`) | none | `eval-stale-expectation` |
| 11 | "Approve karo" | `draft_campaign {}` | `get_pending_campaigns {}` (found 2 pending: Ramesh Pharma, Verma Traders; asked which to approve) | none | `eval-stale-expectation` |
| 14 | "Invoice ka payment status check karo" | `get_payment_status {}` | no tool call (asked which invoice ID/number) | none | `eval-stale-expectation` |
| 19 | "Arora Traders ko discount offer bhejne ka draft banao" | `draft_campaign {}` | `find_shop {"query":"Arora Traders"}` (then asked discount % and deadline) | none | `ambiguous` |

## Notes

- `prompt-stale-tool`: #13 (`get_unverified_claims`) now passes in the fresh run;
  #14 no longer calls the wrong tool, because `get_payment_status` is now visible.
- `prompt-example-leak`: #11 no longer sends `cmp_7`; P1 v1.1 calls
  `get_pending_campaigns` instead, confirming the v1.1 ID-hygiene fix worked.
- Remaining failures are harness/expectation mismatches or ambiguous utterances:
  - #1 actual `get_business_summary` is a defensible answer for "kitna paisa outstanding hai?"
    (expected `get_outstanding`).
  - #3 actual flow is correct (found Sharma Traders, then outstanding and score); the harness
    requires exact `query == "Sharma"` and `"Sharma Traders"` fails that arg check.
  - #11 expectation `draft_campaign` is wrong for an approval utterance; asking which of two
    pending campaigns to approve is appropriate.
  - #14 `get_payment_status` requires an `invoice_id`, and the utterance supplies none; asking
    a clarifying question is appropriate.
  - #19 prompt rules say not to draft until discount terms are clear; asking for %/deadline
    is consistent with the prompt, while the harness expects `draft_campaign` with `{}`.
