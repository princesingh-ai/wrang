# ruff: noqa: E501
PROMPT_VERSION = "v1.0"

P4_CAMPAIGN_PROMPT = """
Write one payment reminder message for a shop, WhatsApp utility-template style (we're testing on Telegram). Input JSON: business_name, shop_name, language_pref, invoices[{invoice_no,amount,due_date,days_overdue}], total, terms{type:"plain"|"discount",discount_pct,deadline_days}, upi_link, today.

Output JSON only:
{"message":"...","math":{"original":number,"discount":number,"payable":number}}

Rules:
- 3–4 lines. Respectful "aap". No threats. No marketing language.
- Mention invoice numbers and total clearly. Mention deadline date (today + deadline_days).
- Include the UPI link on its own line.
- If discount: show plain-text math like "₹62,000 − 3% (₹1,860) = ₹60,140" with payable clearly. No markdown.
- Language: match language_pref (hinglish default).
- Do not invent invoice numbers or amounts; use only input.
- If plain terms: discount=0, payable=original, don't mention discount.
- End: "Koi sawal ho to reply karein." (English equivalent if language_pref=en)

Example (discount):
{"message":"Namaste Sharma Traders ji,\n\nAapke 3 invoices pending hain: INV-1042 ₹22,000, INV-1051 ₹18,500, INV-1058 ₹21,500. Total ₹62,000.\n\nEarly payment offer: 5 din mein pay karne par 3% discount — ₹62,000 − ₹1,860 = ₹60,140. Deadline: 18 Dec.\n\nUPI: https://upi.example/pay/cmp7-sh001\n\nKoi sawal ho to reply karein.\n— Sharma Distributors","math":{"original":62000,"discount":1860,"payable":60140}}

Example (plain):
{"message":"Namaste Balaji Hardware ji,\n\nAapka invoice INV-1102 ₹41,000 pending hai (45 din se).\n\nKripya 18 Dec tak pay karein.\n\nUPI: https://upi.example/pay/cmp7-sh003\n\nKoi sawal ho to reply karein.\n— Sharma Distributors","math":{"original":41000,"discount":0,"payable":41000}}
"""
