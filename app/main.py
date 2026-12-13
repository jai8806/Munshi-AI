"""WhatsApp webhook. Replies "received" at once, then processes the bill in the background.

Meta retries a webhook that doesn't get a fast 200, so we return quickly and ignore
message IDs we've already seen.
"""
from __future__ import annotations

import logging
from datetime import date
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app import voice, whatsapp
from app.agent_client import answer_question
from app.api import router as api_router
from app.config import get_settings
from app.db import get_store
from app.demo import build_draft, run_reconciliation, seed_demo_ledger
from app.extract import get_extractor
from app.pipeline import process_bill
from app.reconcile import all_nudges, owner_summary
from app.returns import owner_due_message

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("munshi")



@asynccontextmanager
async def lifespan(_app: FastAPI):
    if get_settings().demo_seed:
        n = seed_demo_ledger(get_store())
        log.info("demo ledger seeded: %d entries added", n)
    yield


app = FastAPI(title="Munshi AI", lifespan=lifespan)
app.include_router(api_router)

HELP_TEXT = ("🙏 Namaste! I'm Munshi, your bill clerk.\n"
             "📸 Send a photo of any purchase bill: I read it, check the GST and post it to your ledger.\n"
             "💰 Send ITC: I check your GST credit against GSTR-2B.\n"
             "✉️ Send NUDGE: ready-to-forward messages for suppliers who haven't uploaded your bills.\n"
             "📅 Send 3B: what your GSTR-3B will cost, when it's due, and what a late day costs.\n"
             "💬 Or just ask, e.g. \"Kaveri ka kitna atka hai?\"\n"
             "We prepare your books; you or your CA file the returns.")

ITC_WORDS = {"itc", "2b", "gstr2b", "gstr-2b", "credit", "gst credit"}
NUDGE_WORDS = {"nudge", "nudges", "remind", "reminder"}
GREETINGS = {"hi", "hello", "hey", "help", "namaste", "namaskar", "menu", "start", "hii"}
DUE_WORDS = {"3b", "gstr3b", "gstr-3b", "due", "return", "late fee"}



_seen: set[str] = set()  # webhook retry guard; the DB unique index on wa_message_id backs it up


@app.get("/health")
def health():
    return {"ok": True}


def handle_text(sender: str, body: str) -> None:
    word = body.strip().lower().strip(".!?")
    s = get_settings()
    try:
        if word in ITC_WORDS:
            whatsapp.send_text(sender, owner_summary(run_reconciliation(get_store())))
        elif word in DUE_WORDS:
            whatsapp.send_text(sender, owner_due_message(build_draft(get_store()), date.today()))
        elif word in NUDGE_WORDS:
            r = run_reconciliation(get_store())
            nudges = all_nudges(r, s.business_name, s.business_gstin)
            if not nudges:
                whatsapp.send_text(sender, "✅ No supplier needs a reminder right now.")
                return
            whatsapp.send_text(sender, f"✉️ {len(nudges)} message(s) to forward. Long-press → Forward to the supplier:")
            for _, text in nudges:
                whatsapp.send_text(sender, text)
        elif word in GREETINGS or len(word) < 3:
            whatsapp.send_text(sender, HELP_TEXT)
        else:
            store = get_store()
            ans = answer_question(body, recon=run_reconciliation(store), draft=build_draft(store), owner_id=sender)
            log.info("agent answer via %s%s", ans.source, f" (skipped: {ans.rejected})" if ans.rejected else "")
            whatsapp.send_text(sender, ans.text)
    except Exception:
        log.exception("text command failed: %r", body)
        whatsapp.send_text(sender, "❌ Something went wrong. Please try again.")


@app.get("/webhook")
def verify(request: Request):
    q = request.query_params
    token = get_settings().whatsapp_verify_token
    if token and q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == token:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(status_code=403, detail="verification failed")


def handle_image(sender: str, message_id: str, media_id: str) -> None:
    store = get_store()
    if store.bill_by_message_id(message_id):
        return
    try:
        image, mime = whatsapp.download_media(media_id)
        result = process_bill(image, mime, store=store, extractor=get_extractor(),
                              buyer_gstin=get_settings().business_gstin,
                              wa_from=sender, wa_message_id=message_id)
        log.info("bill %s -> %s", result.bill_id, result.status)
        whatsapp.send_text(sender, result.reply_text)
        if get_settings().voice_replies:
            voice.send_voice_reply(sender, result)
    except Exception:
        log.exception("processing failed for message %s", message_id)
        try:
            whatsapp.send_text(sender, "❌ Something went wrong reading that bill. Please send it again.")
        except Exception:
            log.exception("could not send failure reply")


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not whatsapp.verify_signature(raw, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=401, detail="bad signature")
    payload = await request.json()
    whatsapp.note("webhook_ok", messages=sum(len(c.get("value", {}).get("messages", []))
                                            for e in payload.get("entry", []) for c in e.get("changes", [])))

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                mid, sender, mtype = msg.get("id"), msg.get("from"), msg.get("type")
                whatsapp.note("message_received", type=mtype, sender=whatsapp.last4(sender))
                if not mid or mid in _seen:
                    continue
                _seen.add(mid)

                media_id = None
                if mtype == "image":
                    media_id = msg["image"]["id"]
                elif mtype == "document" and msg["document"].get("mime_type", "").startswith(("image/", "application/pdf")):
                    media_id = msg["document"]["id"]

                if media_id:
                    background.add_task(whatsapp.send_text, sender, "📥 Received. Reading your bill…")
                    background.add_task(handle_image, sender, mid, media_id)
                elif mtype == "text":
                    background.add_task(handle_text, sender, msg.get("text", {}).get("body", ""))
                else:
                    background.add_task(whatsapp.send_text, sender, HELP_TEXT)
    # Always 200 for well-formed calls (status updates included), or Meta keeps retrying.
    return {"ok": True}
