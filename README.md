# Munshi AI

WhatsApp back office for micro enterprises (Tech4Bharat 2026, Theme 3, Problem 3.1).
The shop owner sends a photo of a purchase bill. Munshi reads it, checks the GST in code,
posts it to the ledger or sends it to the accountant for review, and replies on WhatsApp.

**We prepare. The owner or their CA files.**

## Status
- [x] Flow 1: WhatsApp image → Gemini extraction → validators → ledger row or review queue → reply
- [x] Flow 3: ITC at risk vs GSTR-2B (SIMULATED 2B), supplier-wise, with drafted supplier nudges
- [x] Accountant dashboard (Streamlit): review queue with bill image, ledger, ITC at risk, audit log
- [x] GSTR-3B draft (set-off per Rule 88A, JSON for CA review), late fee and interest calculator
- [x] Reconciliation agent on Lyzr: owner asks in plain Hindi/English; every rupee in the answer is checked against code-computed figures
- [x] Voice reply after each bill (Sarvam Bulbul, Hindi, English or Kannada), sent as a WhatsApp voice note

## How a bill is checked
All checks are plain Python with `Decimal`. The model only transcribes.

| Check | What it catches |
|---|---|
| GSTIN format + mod-36 checksum | OCR slips and fake/typo GSTINs |
| Taxable × rate = tax, per rate line | Wrong tax, CGST/SGST vs IGST charged wrongly for the state |
| Lines sum to taxable; taxable + tax = total | Misread amounts |
| Rate is a current GST slab (`rules.json`) | Non-existent rates, old 12%/28% slabs after Sep 2025 |
| Supplier GSTIN + invoice no. + total | The same bill sent twice, even with different formatting |
| Perceptual image hash | The same photo sent twice |
| Per-field model confidence < 0.8 | Faded or handwritten fields: go to review, never posted silently |

## Flow 3: ITC at risk
GST credit can only be claimed for bills that appear in the buyer's GSTR-2B. Munshi matches the
ledger against 2B (supplier GSTIN + invoice number, falling back to date + amount when the number was
misread) and reports, in rupees:
- suppliers who haven't uploaded at all, or left a bill out;
- bills uploaded with a lower value;
- bills marked ITC-not-available;
- bills in 2B that are missing from the books (credit the owner hasn't claimed).

On WhatsApp, send **ITC** for the summary and **NUDGE** for one ready-to-forward message per supplier.
`GET /api/reconcile` returns the same as JSON.

Demo data (`fixtures/`) is SIMULATED and hand-checkable: ₹4,320 at risk = 2,160 + 1,440 + 720.

## Accountant dashboard
`streamlit run dashboard/app.py` (with the API running). It reads `MUNSHI_API_URL` and `API_TOKEN`.
- **Review queue:** bill photo next to the extracted fields; low-confidence fields marked. Corrections are
  re-validated by the same code as WhatsApp bills. Approve with override is allowed and logged; posting a
  duplicate is never allowed. The owner gets a WhatsApp message when the accountant approves or rejects.
- **ITC at risk:** headline figures, supplier-wise table, every invoice, and the supplier messages.
- **Ledger:** by month, with totals and CSV download.
- **Audit log:** who did what, agent or accountant.

## GSTR-3B draft and late fee
- Output tax (sales summary) minus ITC claimable as per GSTR-2B, set off per Rule 88A, gives the cash to pay.
  It also shows how much less the owner pays if suppliers upload the missing bills first.
- Late fee and interest are separate: ₹25/day per Act (CGST + SGST = ₹50/day), capped by last year's turnover
  (Notification 19/2021-CT); interest 18% p.a. on the cash tax for each day late.
- WhatsApp **3B**: due date, cash to pay, cost of each late day. Dashboard: pick a filing date to see the
  cost, plus a stand-alone calculator. JSON draft in the GSTR-3B table layout, for the CA to check.

## Reconciliation agent (Lyzr)
Any WhatsApp text that isn't a command ("Kaveri ka kitna atka hai?") goes to the reconciliation agent
on Lyzr Agent Studio, together with FACTS computed by code (ITC at risk, suppliers, 3B cash, late fee).
**Code checks the answer:** every rupee amount in it must appear in FACTS, or the answer is thrown
away. Chain: Lyzr → Gemini directly → the code-built summary, so the owner always gets a correct reply.
The agent can also call Munshi's read-only tools (`reconcile`, `gstr3b`, `late_fee`) via the OpenAPI
file from `scripts/export_lyzr_tools.py`. Dashboard → ITC tab → **Ask Munshi** shows which backend answered.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # fill in keys
pytest -q
uvicorn app.main:app --reload --port 8000
```

Try extraction on photos without WhatsApp: `python scripts/try_bill.py path/to/bill.jpg`

Without `SUPABASE_URL` the app uses an in-memory store. For Supabase, run `supabase/schema.sql`
in the SQL editor and create a private storage bucket named `bills`.

## WhatsApp setup
1. Meta developer app → add WhatsApp → note the test number's Phone number ID.
2. Add up to 5 recipient numbers (the test number can only message these).
3. Create a System User token with `whatsapp_business_messaging` permission (the API Setup token expires in 24h).
4. Expose the server (`ngrok http 8000` or the deployed URL), set the webhook to `https://…/webhook`
   with your `WHATSAPP_VERIFY_TOKEN`, and subscribe to `messages`.
5. Message the bot first before each demo: replies only work within 24h of your last message.

## Deploy
Step by step in [DEPLOY.md](DEPLOY.md): Supabase, Gemini, WhatsApp, Render Blueprint (`render.yaml`, two
Docker services in Singapore), webhook, smoke test (`scripts/smoke_deployed.py`) and a demo-day checklist.
The dashboard needs `DASHBOARD_PASSWORD`; the API needs `API_TOKEN`.
