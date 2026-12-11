"""WhatsApp webhook. Replies "received" at once, then processes the bill in the background.

Meta retries a webhook that doesn't get a fast 200, so we return quickly and ignore
message IDs we've already seen.
"""
from __future__ import annotations

import logging

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app import whatsapp
from app.config import get_settings
from app.db import get_store
from app.extract import get_extractor
from app.pipeline import process_bill

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("munshi")

app = FastAPI(title="Munshi AI")

HELP_TEXT = ("🙏 Namaste! I'm Munshi, your bill clerk.\n"
             "Send me a photo of any purchase bill and I'll read it, check the GST and post it to your ledger.\n"
             "We prepare your books; you or your CA file the returns.")

_seen: set[str] = set()  # webhook retry guard; the DB unique index on wa_message_id backs it up


@app.get("/health")
def health():
    return {"ok": True}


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

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                mid, sender, mtype = msg.get("id"), msg.get("from"), msg.get("type")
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
                else:
                    background.add_task(whatsapp.send_text, sender, HELP_TEXT)
    # Always 200 for well-formed calls (status updates included), or Meta keeps retrying.
    return {"ok": True}
