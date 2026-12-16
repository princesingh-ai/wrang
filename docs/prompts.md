# Prompt versions

Canonical full text is in [`docs/decisions.md`](decisions.md); the runtime constants live
in `app/llm/prompts/` and are rendered with `render()` (simple `{token}` replacement so
JSON braces in the instructions are untouched). Every LLM call records the prompt name,
model, temperature, raw output, parsed JSON and (for P1) tool results in
`interactions.meta_json`.

| Prompt | Constant | File | Temp | Used by | Trigger / fallback |
|--------|----------|------|------|---------|--------------------|
| P1 owner orchestrator | `P1_OWNER_PROMPT` | `p1_owner_v1_1.py` (v1.0 kept in `p1_owner.py`) | 0.2 | `app/llm/orchestrator_loop.py` | Every owner message. Max 4 tool calls. Two malformed JSON responses in a row → P5. |
| P2 customer classifier | `P2` | `p2_classifier.py` | 0.2 | `app/core/customer_handler.py` | Every shop reply. One retry on invalid JSON, then intent `other`. |
| P3 customer reply drafter | `P3` | `p3_drafter.py` | 0.5 | `app/core/customer_handler.py` | After deterministic handling of P2 intent. Missing `SARVAM_API_KEY` or failure → neutral fallback reply. |
| P4 campaign message drafter | `P4` | `p4_campaign.py` | 0.5 | `app/llm/campaign_drafter.py` | Inside `draft_campaign` after tool-computed math and link creation. Any math mismatch, brand leak fix or failure → deterministic `build_message` fallback. |
| P5 fallback owner router | `P5` | `p5_fallback.py` | 0.0 | `app/llm/orchestrator_loop.py` | Only after P1 emits malformed JSON twice in a row. Deterministic intent-to-tool mapping. |

## Versioning rules

- Prompt version = prompt file constant name (`p1_owner` … `p5_fallback`), stored as
  `prompt` in `meta_json`; `PROMPT_VERSIONS` in `app/llm/prompts/__init__.py` maps P1–P5.
- Any text edit to a prompt must be mirrored in `docs/decisions.md` and called out in the
  commit body (a model swap also changes `SARVAM_MODEL` and should be noted in evals).
- Guardrails that must never be removed from the text or code: tools are the only source
  of money figures, unknown/unloaded data never guesses, no unpaid confirmation, no
  discount unless owner-approved, generic "buttons"/"cards" wording, never show the
  product name to shops.
- After prompt edits run `uv run pytest -q`, `uv run python scripts/eval_owner.py` and
  `uv run python scripts/eval_customer.py` with a real `SARVAM_API_KEY`, and record the
  pass counts in the PR.

## Tool catalog

P1 receives the rendered `TOOL_CATALOG` from `app/mcp_client.py`. The client enforces
`ALLOWED_TOOLS` per server so a hallucinated tool name returns
`{"ok": false, "error": "unknown tool ..."}` to the loop instead of executing.
