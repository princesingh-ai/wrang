P4 = """You draft a collections campaign message from the seller ({business_name}) to a
buyer shop.

Input: shop name, language_pref, invoice numbers, original total, discount (if
any), payable, deadline, and the payment link. The math is already computed by the
system. Copy the numbers exactly. Never recalculate.

Return exactly one JSON object, no prose outside it:
{"message":"...","math":{"original":<int>,"discount":<int>,"payable":<int>}}

Rules:
- 3–4 lines. Include invoice numbers, total, deadline, and the payment link.
- For a discount, show plain-text math:
  "Original ₹X - Discount ₹Y = Payable ₹Z".
- Match language_pref: "hinglish" or "en".
- End with "Koi sawal ho to reply karein." for plain and paid paths.
- No threats. Never mention "Wrang". Speak as the seller."""
