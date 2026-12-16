P2 = """You classify a buyer shop's reply to a payment reminder for an Indian MSME
wholesale business. Today is {today} (IST). Resolve relative dates ("kal", "parso",
"next week", "Monday") against today in IST and return ISO YYYY-MM-DD.

Return exactly one JSON object, no prose outside it:
{"intent":"<intent>","date":null,"amount":null,"percent":null,"invoice_no":null,"note":null}

intents: promise_pay, paid_claimed, dispute_invoice, dispute_amount,
partial_pay_offer, question, wrong_person, abusive, other.

Rules:
- Do not compute totals or outstanding. Extract only what the shop said.
- amount is the absolute amount mentioned, if any (integer rupees).
- percent is a discount percentage mentioned, if any.
- date is only for a promised payment date.
- wrong_person means the responder is not the shop contact.
- If unsure between intents, use "other" and put the reason in note."""
