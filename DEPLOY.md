# Deploying Munshi AI

About an hour, mostly waiting on Meta. Do the steps in order. Nothing secret goes in the repo:
every key is typed into Render or Supabase.

## 0. Deploy from `main`
Render deploys a branch. All work is merged into `main`; pick `main` in step 4.

## 1. Supabase (10 min)
1. supabase.com → New project. Region: **Mumbai (ap-south-1)**.
2. SQL Editor → paste `supabase/schema.sql` → Run.
3. Storage → New bucket → name `bills`, **private**.
4. Project Settings → API: copy the **Project URL** and the **service_role** key (not the anon key).

Free projects pause after about a week without activity. The finale is 27 Dec: open the project on the
25th or 26th and run the smoke test (step 6).

## 2. Gemini (5 min)
1. aistudio.google.com → Get API key.
2. Locally: put it in `.env`, then run `python scripts/check_gemini.py` and pick the newest
   non-preview Flash model for `GEMINI_MODEL`.
3. Run `python scripts/check_bills.py`: the four SIMULATED demo bills must all PASS with real Gemini.
   Then put 8–10 real bill photos in `fixtures/bills/real/` (gitignored; see `fixtures/bills/README.md`)
   and run it on that folder too.

## 2b. Sarvam voice (5 min)
1. dashboard.sarvam.ai → API key.
2. Locally: `SARVAM_API_KEY=... python scripts/try_voice.py` and listen to `munshi_voice.ogg`.
   Try a few voices with `SARVAM_SPEAKER=priya` (or kavitha, shubh, ...). Keep the one you like.
3. Voice is optional: without a key the bot just sends text.

## 3. WhatsApp Cloud API (20 min)
1. developers.facebook.com → My Apps → Create app → type **Business** → add **WhatsApp**.
2. WhatsApp → API Setup: note the **Phone number ID** of the test number. Under "To", add and verify
   each phone that will message the bot (max 5: the team plus the demo phone).
3. Permanent token: business.facebook.com → Settings → Users → **System users** → Add (Admin) →
   Assign assets: your app (full control) → **Generate token** with `whatsapp_business_messaging` and
   `whatsapp_business_management`, expiry **Never**. (The token on the API Setup page dies in 24 h.)
4. App Dashboard → Settings → Basic → **App secret**.

## 4. Render (15 min)
1. render.com → New → **Blueprint** → choose this repo. It reads `render.yaml` and creates
   `munshi-api` and `munshi-dashboard` in Singapore.
2. Fill in the secrets it asks for: WhatsApp token, phone number ID, app secret, Gemini key and model,
   Supabase URL and service key, Sarvam key, and a dashboard password.
   `API_TOKEN` and `WHATSAPP_VERIFY_TOKEN` are generated for you.
3. Both services use Render's **Free** plan (no card needed). A free instance sleeps after about
   15 minutes without traffic, and the first request after that waits for it to wake (up to a minute).
   On wake the API restarts: with `DEMO_SEED=1` the demo ledger is seeded again, but without Supabase
   any bills sent earlier are gone. Before going on stage, open `/health` and the dashboard, then run the
   smoke test (step 6) so both are awake. For a real shop, switch `plan:` to `starter` in `render.yaml`.
4. Wait for both deploys to go green. Note the API URL, e.g. `https://munshi-api-xxxx.onrender.com`.

## 5. Connect the webhook (5 min)
1. Render → munshi-api → Environment: copy the generated `WHATSAPP_VERIFY_TOKEN`.
2. Meta → WhatsApp → **Configuration** → Webhook → Edit:
   - Callback URL: `https://munshi-api-xxxx.onrender.com/webhook`
   - Verify token: the value from step 1 → **Verify and save**.
3. Webhook fields → **messages** → Subscribe.

## 5b. Lyzr reconciliation agent (15 min, time-box it)
Without Lyzr keys, Gemini answers the owner's questions directly. Nothing breaks.
1. studio.lyzr.ai → create an agent ("Munshi Reconciliation"). Paste `lyzr/reconciliation_agent.md` as
   its instructions. Pick a capable model.
2. Optional, the "agent calls our tools" part: run
   `python scripts/export_lyzr_tools.py https://munshi-api-xxxx.onrender.com`, then in Studio add a
   custom tool from the OpenAPI file `lyzr/munshi_tools.openapi.json`, with header `X-API-Key` = your
   `API_TOKEN`. Attach it to the agent.
3. Copy the agent ID and your Lyzr API key into Render (`LYZR_AGENT_ID`, `LYZR_API_KEY`).
4. Dashboard → ITC tab → Ask Munshi → "Kaveri ka kitna atka hai?". The caption must say
   **Answered by: Lyzr agent**. If it says Gemini, the "skipped" text tells you why.

## 6. Smoke test (1 min, before every rehearsal)
```bash
python scripts/smoke_deployed.py https://munshi-api-xxxx.onrender.com \
  --api-token <API_TOKEN> --verify-token <WHATSAPP_VERIFY_TOKEN> --app-secret <WHATSAPP_APP_SECRET>
```
All checks must pass. This also proves the Supabase connection works.
Add `--rehearsal` to also reset the demo data and check every demo figure (₹4,320, ₹6,920, ₹500, ₹34.13).
It wipes the store, so only with `DEMO_SEED=1` on the demo deployment.

## 7. First live run
From a verified phone, message the test number:
1. `hi` → help text. (Also opens the 24-hour reply window.)
2. `ITC` → ₹4,320 at risk. `NUDGE` → three supplier messages. `3B` → the return summary.
3. The demo bills in `fixtures/bills/demo/` → posted, review, duplicate, review (see `REHEARSAL.md`).
4. Open the dashboard URL, sign in, and check that the bill appears.

If nothing comes back, check `GET /api/whatsapp/status` (header `X-API-Key: <API_TOKEN>`) before reading
logs. It says whether the token works (Meta's own answer, never the token) and lists recent webhook
deliveries and failed replies, with Meta's error. What each symptom meant when we set this up (13 Dec):

| Symptom | Cause | Fix |
|---|---|---|
| Meta: "callback URL or verify token couldn't be validated", log shows `GET /webhook … 200` | Free instance was waking up; Meta timed out | Click **Verify and save** again once the service is Live |
| `POST /webhook … 401`, log `signature mismatch … fingerprint …` | `WHATSAPP_APP_SECRET` is not the secret of the app that owns the webhook | Copy (or reset) App settings → Basic → App secret of *that* app |
| Dashboard **Test** reaches the webhook, real messages never do (`events` stays empty) | App unpublished, or the WhatsApp account not subscribed to the app | Publish the app (privacy policy: `PRIVACY.md`); then `POST /<WABA_ID>/subscribed_apps` with the token |
| `token_check` fails with code 190 "Session has expired" | The API Setup token lasts 24 h | Use a system-user token with expiry **Never** (step 3) |
| `send_failed` with 131030 | Phone not in the test number's recipient list | API Setup → **To** → add and verify the number |
| `send_failed` with 400 and nothing else wrong | Token pasted with extra text | Re-paste; Munshi strips spaces and a `Bearer ` prefix |

## Demo-day checklist
- [ ] Message the bot from the demo phone within 24 h before going on stage.
- [ ] `smoke_deployed.py ... --rehearsal` passes (it also resets the demo data, so counts start clean).
- [ ] Demo bills `fixtures/bills/demo/01..04` on the phone. Run sheet: `REHEARSAL.md`.
- [ ] A screen recording of a full run, in case the venue Wi-Fi fails.
