# Munshi AI: Tech4Bharat prototype (Theme 3, Problem 3.1, team phoenix777)

WhatsApp back office for micro enterprises. Owner sends bill photos; agent
extracts, validates, posts to ledger, reconciles vs mock GSTR-2B, alerts
ITC at risk in rupees. Accountant reviews in a dashboard. We PREPARE, never
file.

Deadline: treat 13 Dec 2026 23:59 IST as the real deadline until 15 Dec is
confirmed in writing. Feature freeze the day before the deadline at noon.

## Rules
- LLM extracts and drafts. Python code validates and computes. No LLM arithmetic.
- Money is `Decimal`, never float. Round with ROUND_HALF_UP to paise.
- All rates/dates/late-fee logic come from `app/rules.json` only (it carries an `as_of` date).
- Anything simulated is labelled "SIMULATED" in UI and replies.
- Low-confidence or failed-validation bills go to the review queue. Never post silently.
- Agents run on Lyzr Agent Studio, behind `app/agent_client.py`, with direct
  Gemini fallback. Read Lyzr docs before integrating; do not guess the API.
- Keep it simple: FastAPI BackgroundTasks, no Redis, no LangGraph.
- Never commit secrets. The repo is public. Keys live in `.env` (gitignored); document them in `.env.example`.
- Storage goes through the `Store` interface in `app/db.py` (`MemoryStore` for tests, `SupabaseStore` for real).

## Stack
FastAPI, Supabase Postgres, Meta WhatsApp Cloud API (test number),
Gemini Flash vision (JSON schema output, model set by `GEMINI_MODEL`), Lyzr agents,
Sarvam Bulbul TTS (+ffmpeg to OGG/Opus), Streamlit dashboard. Deploy with Docker
(ffmpeg must be in the image) on a host that does not sleep during the demo.

## Layout
app/main.py (webhook) | app/whatsapp.py | app/extract.py | app/pipeline.py
app/validators.py (GSTIN mod-36, tax math, dedupe on GSTIN+invoice no+amount,
imagehash secondary) | app/rules.json | app/db.py | app/reconcile.py (ITC at risk)
app/demo.py (seed fixture ledger, run_reconciliation) | fixtures/ledger_demo.json
app/billcheck.py (run a folder of bill photos vs expected.json) | fixtures/bills/demo, fixtures/bills/real
app/api.py (/api/*, X-API-Key = API_TOKEN) | app/review.py (accountant approve/reject; re-validates, never posts duplicates)
app/agent_client.py (Lyzr wrapper + fallback) | app/voice.py
fixtures/bills/ | fixtures/gstr2b_mock.json (real GSTR-2B structure,
2 missing suppliers, 1 value mismatch) | dashboard/app.py | supabase/schema.sql | tests/

## Build order
1. [x] Webhook receives image, replies "received"
2. [x] Gemini extraction -> validators -> ledger row
3. [~] Dedupe + wrong-GSTIN flagged, low confidence -> review queue. SIMULATED demo bills in fixtures/bills/demo
   (scripts/make_demo_bills.py, tests/test_bill_fixtures.py); scripts/check_bills.py runs them and
   fixtures/bills/real/ (gitignored) through real Gemini. Demo bills pass 4/4 with gemini-3.8-flash (13 Dec).
   Left: run it on real photos.
4. [x] Reconcile vs mock 2B -> "Rs X ITC at risk" + supplier nudge draft
5. [x] Streamlit: review queue, ledger, ITC table, audit log
6. [x] Reconciliation agent (app/agent_client.py): Lyzr -> Gemini -> code summary, number guard on every reply; tools spec via scripts/export_lyzr_tools.py; instructions in lyzr/reconciliation_agent.md
7. [x] GSTR-3B totals + JSON export, late-fee calculator (app/returns.py)
8. [x] Bulbul voice reply in Flow 1 (app/voice.py: template text -> Sarvam WAV -> ffmpeg OGG/Opus -> WhatsApp audio; VOICE_REPLIES=1)
9. [~] Deployed 13 Dec on Render free plan (API only, branch of PR #4); smoke test --rehearsal passes, Lyzr answers live.
   WhatsApp: webhook verified, secret and phone number ID OK; blocked on a permanent (system-user) token and
   subscribing the WhatsApp account to the app (DEPLOY.md, step 7 table). Debug with GET /api/whatsapp/status.
   Left: dashboard service, Supabase, Sarvam key, rehearse with REHEARSAL.md, record video.
   Demo voice is Hindi (VOICE_LANGUAGE=hi-IN), decided 11 Dec.

## Late fee and interest (app/returns.py, rules.json)
Two separate charges. Late fee: Rs 25/day per Act (CGST, SGST), Rs 10/day per Act for nil returns,
capped per Act at 250 (nil) / 1,000 (turnover <= 1.5 Cr) / 2,500 (<= 5 Cr) / 5,000 (Notification 19/2021-CT;
from secondary sources, check gazette before quoting). Interest: 18% p.a. simple on cash tax from the day after
the due date. Set-off follows Rule 88A (IGST credit first). Demo: cash 6,920; filed 30 Dec -> fee 500 +
interest 34.13. Sales come from fixtures/sales_demo.json (SIMULATED). WhatsApp command: 3B.

## Commands
- `python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt`
- `pytest -q`
- `python scripts/smoke_deployed.py <url> --api-token .. --verify-token .. --app-secret ..` against a deployment
- Demo reset: POST /api/demo/reset (only with DEMO_SEED=1) or dashboard sidebar → Rehearsal
- `uvicorn app.main:app --reload --port 8000`
- `streamlit run dashboard/app.py` (reads MUNSHI_API_URL, API_TOKEN; only talks to /api)
- `python scripts/check_gemini.py` lists Flash models your key can use.
- `python scripts/check_bills.py [folder]` checks bill photos with real Gemini against expected.json.
- `python scripts/try_voice.py` writes the voice reply to munshi_voice.ogg (needs SARVAM_API_KEY).
- Sarvam field names come from their SDK: `language_code` (not target_language_code).

## Demo fixture (Flow 3), hand-checked
ITC at risk Rs 4,320 = Kaveri 2,160 (not filed) + Ganesh 1,440 (not filed, IGST) + Nandini 720
(2B has 9,600 vs 24,000 at 5%). Book ITC 10,600, safe 6,280. Coastal Spices Rs 90 in 2B, not in books.
Change fixtures only together with tests/test_reconcile.py.
WhatsApp commands: ITC (summary), NUDGE (one forwardable message per supplier). API: GET /api/reconcile.

## Tests required
GSTIN checksum, tax math, duplicate catch, ITC figure hand-checked to the rupee,
late fee + interest computed in code.
