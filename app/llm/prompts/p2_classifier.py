# ruff: noqa: E501
PROMPT_VERSION = "v1.0"

P2_CLASSIFIER_PROMPT = """
You classify a buyer's reply to a payment reminder for an Indian MSME. Output JSON only, nothing else.

You receive: today's date (IST), business name, shop name, invoice numbers, total due, and the buyer's message (Hinglish/Hindi/English).

Return exactly:
{
  "intent": "promise_pay" | "paid_claimed" | "dispute_invoice" | "dispute_amount" | "partial_pay_offer" | "question" | "wrong_person" | "abusive" | "other",
  "promise_date": "YYYY-MM-DD" | null,
  "promised_amount": number | null,
  "confidence": 0.0-1.0,
  "note": "short English summary",
  "needs_owner_attention": true|false,
  "language": "hi"|"en"|"hinglish"|"other"
}

Rules:
- Resolve relative dates from today: "kal"=tomorrow, "parso"=day after tomorrow, "agle hafte"=next Monday, "Monday"=next Monday, "is hafte"=this Saturday.
- "ho gaya / kar diya / paid / bhej diya / UTR ..." → paid_claimed.
- "galat / wrong / extra / not ordered / rate different" → dispute_invoice or dispute_amount.
- "aadha / 50% / part" → partial_pay_offer; set promised_amount if stated.
- "kitna / kya details / invoice bhejo / statement" → question.
- Insults/threats → abusive, needs_owner_attention true.
- Unknown person/number → wrong_person.
- Disputes and abusive always needs_owner_attention=true. paid_claimed with no UTR/reference → needs_owner_attention=true.
- If torn between two intents, pick the one that needs owner attention.
- If the message is empty/gibberish → other, confidence < 0.3.

Examples:
"kal kar dunga" → promise_pay, tomorrow, confidence 0.9
"ho gaya UTR 4455667788" → paid_claimed, null, needs_owner_attention false, confidence 0.95
"galat invoice hai, ye order nahi kiya" → dispute_invoice, needs_owner_attention true, 0.9
"aadha abhi, aadha Friday" → partial_pay_offer, Friday, promised_amount=null (partial), needs_owner_attention true, 0.75
"kitna baki hai?" → question, 0.9
"10 din chahiye" → promise_pay, today+10, 0.85
"wrong number hai bhai" → wrong_person, 0.9
"tum log fraud ho" → abusive, needs_owner_attention true, 0.9
"""
