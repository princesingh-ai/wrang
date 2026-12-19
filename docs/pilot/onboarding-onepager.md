# Wrang Pilot — Onboarding One-Pager

## Kya hai ye (What this is)

Wrang aapke udhaar (outstanding) payments WhatsApp/Telegram pe follow up karta hai.
Aap approve karte ho, AI reminders bhejta hai, Razorpay se payment hota hai.


## Day 1 — ledger upload (first wholesaler)

1. **Export from your software** — Tally / Busy / Vyapar / Excel se Master (shops) aur
   Invoices ka `.xlsx` ya `.csv` export nikalein. Jo columns samajh na aayein, unhein
   waise hi chhod dein; Wrang matching column naam dhoondh lega
   (`docs/pilot/ledger-column-reference.md`).
2. **Send the file to the owner bot** (`@wrang_owner_bot`) on Telegram. `/template`
   se sample file bhi mil sakti hai. File 10 MB se chhoti honi chahiye.
3. **Check the preview card** — valid rows, issues with row numbers, kitni shops pehle
   se hain, total outstanding aur nayi shops. Galtiyan ho to **Download errors CSV**
   lein, file theek karke dobara bhejein, ya **Cancel** karein. Kuch bhi commit nahi
   hota jab tak aap **Confirm Import** na dabayein.
4. **Confirm Import** — sahi rows turant save ho jaati hain; galat rows skip hoti hain
   aur audit ke liye `imports` me rehti hain.
5. **Link your shops** — owner bot me `/link <shop ka naam ya id>` bhejein aur shop ko
   `https://t.me/<customer_bot>?start=link_...` link forward karein. Shop ke link kholte
   hi uska customer bot account link ho jayega aur aapko confirmation aayega. Link
   single-use hai aur 7 din me expire hota hai.
6. **Day 1 — also send payment history so track record works** — apne software se
   Receipt/Payment/Paid/Received history ka `.xlsx` ya `.csv` export bhejein (ya Full
   export me Master + Invoices + transactions ek saath bhejein). 5 se zyada payment
   transactions hone par Wrang ka deterministic credit score (Reliable/Okay/Risky) aur
   rating card ban jaata hai; kam transactions par shop `New` rehti hai. `/score <shop>`
   se score card dekhein; `/score_override <shop> <label> <reason>` se label override
   kar sakte hain aur `/score_reset <shop>` se wapas computed score par aa sakte hain.
7. **Quick add** — ek-ek shop `/addshop Naya shop: Sharma Traders, 9876543210,
   sharma@x.com` se bhi add ho sakti hai.

## Kya milega (What you get)

- Automated payment reminders — sirf approved campaigns ke liye.
- Owner chat console (Telegram) — "kaun pending hai" jaise sawaal ka jawab.
- "2 lakh urgent" campaign planner — overdue shops ko priority se target karta hai.
- Razorpay payment links — shop ko seedha link, payment aapke account mein.
- Daily summary — subah outstanding, aaj ke reminders aur payments ka update.

## Aapko kya karna hai (What you do)

- Apna ledger upload karna (CSV/Excel).
- Campaigns approve karna (draft pehle aata hai; bhejne se pehle aapki haan).
- Bank account confirm karna (Razorpay ke liye).
- Koi bhi dispute/claim ho to humein forward karna.
- Chat pe feedback dena — kya kaam kiya, kya nahi.

## Kya hum nahi karte (What we don't do)

- Koi legal action ya phone calls nahi.
- Koi SMS nahi.
- Koi WhatsApp spam nahi — sirf aapke approve kiye messages jaate hain.
- Aapke Razorpay dashboard access nahi karte.

## Payment flow (trust section)

Razorpay link aapke account se banta hai.
Paisa seedha aapke bank account mein aata hai.
Hum kabhi OTP/UPI PIN nahi maangte. Confirmation Razorpay se aata hai, shop ke message se nahi.

## Pilot terms

- 30 days pilot.
- Free for friendly testers (ya ₹[PRICE] pilot).
- No lock-in — jab chahe band kar sakte ho.
- Feedback weekly (hafta mein ek chhota review).

## Contact

[your name, WhatsApp number]
