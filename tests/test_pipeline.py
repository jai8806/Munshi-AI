import hashlib
import hmac
import io
import json
from datetime import date
from decimal import Decimal

import pytest
from PIL import Image, ImageDraw

from app.db import MemoryStore
from app.extract import ExtractionError
from app.models import BillExtraction, FieldConfidence, TaxLine
from app.pipeline import inr, process_bill
from tests.test_validators import HIGH, KA_BUYER, KA_SUPPLIER

TODAY = date(2026, 12, 11)


def png(seed: int) -> bytes:
    """Distinct synthetic 'bill' images so the image-hash check doesn't fire by accident."""
    img = Image.new("L", (256, 256), 255)
    d = ImageDraw.Draw(img)
    for i in range(12):
        x = (seed * 37 + i * 53) % 230
        y = (seed * 91 + i * 29) % 230
        d.rectangle([x, y, x + 20 + seed % 15, y + 8], fill=0)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def extraction(**kw) -> BillExtraction:
    base = dict(supplier_name="Sri Lakshmi Traders", supplier_gstin=KA_SUPPLIER,
                invoice_number="SLT/26-27/0042", invoice_date="2026-11-20",
                tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, cgst=900, sgst=900)],
                taxable_value=10000, cgst=900, sgst=900, total_amount=11800, confidence=HIGH)
    base.update(kw)
    return BillExtraction(**base)


class FakeExtractor:
    def __init__(self, *results):
        self.results = list(results)

    def __call__(self, image, mime_type):
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def run(store, ext, seed, **kw):
    return process_bill(png(seed), "image/png", store=store, extractor=ext,
                        buyer_gstin=KA_BUYER, wa_from="919800000000", today=TODAY, **kw)


def test_clean_bill_posts_to_ledger():
    store = MemoryStore()
    r = run(store, FakeExtractor(extraction()), 1)
    assert r.status == "posted"
    assert len(store.ledger) == 1
    entry = store.ledger[0]
    assert entry["taxable_value"] == "10000.00" and entry["total_amount"] == "11800.00"
    assert store.bills[r.bill_id]["status"] == "posted"
    assert "Posted" in r.reply_text and "₹11,800.00" in r.reply_text
    assert [a["action"] for a in store.audit_log] == ["posted"]


def test_bill_level_tax_missing_posts_tax_from_lines():
    lines = [TaxLine(rate_percent=5, taxable_value=8000, cgst=200, sgst=200),
             TaxLine(rate_percent=18, taxable_value=4200, cgst=378, sgst=378)]
    store = MemoryStore()
    r = run(store, FakeExtractor(extraction(tax_lines=lines, taxable_value=12200, cgst=None, sgst=None,
                                            total_amount=13356)), 1)
    assert r.status == "posted" and r.issues == []
    entry = store.ledger[0]
    # ITC on the ledger comes from the lines, not zero.
    assert (entry["cgst"], entry["sgst"]) == ("578.00", "578.00")


def test_duplicate_never_posted_twice():
    store = MemoryStore()
    ext = FakeExtractor(extraction(), extraction(invoice_number="SLT 26-27 42"))
    first = run(store, ext, 1)
    second = run(store, ext, 2)
    assert first.status == "posted" and second.status == "duplicate"
    assert len(store.ledger) == 1
    assert store.bills[second.bill_id]["duplicate_of"] == first.bill_id
    assert "Duplicate" in second.reply_text


def test_same_photo_resent_with_different_reading_goes_to_review():
    store = MemoryStore()
    ext = FakeExtractor(extraction(), extraction(invoice_number="SLT/26-27/0048"))
    run(store, ext, 1)
    again = run(store, ext, 1)  # identical image bytes
    assert again.status == "review"
    assert "image_duplicate" in [i.code for i in again.issues]
    assert len(store.ledger) == 1


def test_wrong_gstin_goes_to_review_not_ledger():
    store = MemoryStore()
    r = run(store, FakeExtractor(extraction(supplier_gstin="29ABCDE1234F1ZX")), 1)
    assert r.status == "review"
    assert store.ledger == []
    assert store.review[0]["bill_id"] == r.bill_id
    assert "invalid" in r.reply_text


def test_low_confidence_goes_to_review():
    store = MemoryStore()
    r = run(store, FakeExtractor(extraction(confidence=HIGH.model_copy(update={"taxable_value": 0.5}))), 1)
    assert r.status == "review" and store.ledger == []


def test_extraction_failure_rejected_with_friendly_reply():
    store = MemoryStore()
    r = run(store, FakeExtractor(ExtractionError("timeout")), 1)
    assert r.status == "rejected" and store.ledger == []
    assert "clearer" in r.reply_text


def test_rejected_bill_does_not_block_a_later_good_one():
    store = MemoryStore()
    ext = FakeExtractor(extraction(confidence=HIGH.model_copy(update={"total_amount": 0.2})), extraction())
    r1 = run(store, ext, 1)
    assert r1.status == "review"
    # Same bill re-sent as a clearer photo: it's a duplicate of the one under review, not posted twice.
    r2 = run(store, ext, 2)
    assert r2.status == "duplicate"


@pytest.mark.parametrize("amount,text", [
    (Decimal("0"), "₹0.00"),
    (Decimal("999.5"), "₹999.50"),
    (Decimal("4320"), "₹4,320.00"),
    (Decimal("123456.78"), "₹1,23,456.78"),
    (Decimal("12345678"), "₹1,23,45,678.00"),
])
def test_indian_rupee_format(amount, text):
    assert inr(amount) == text


# ---------------------------------------------------------------- webhook

def image_payload(mid="wamid.1"):
    return {"entry": [{"changes": [{"value": {"messages": [
        {"id": mid, "from": "919800000000", "type": "image", "image": {"id": "media-1", "mime_type": "image/jpeg"}}
    ]}}]}]}


def test_webhook_verify(client, monkeypatch):
    import app.main as main
    from app.config import Settings
    monkeypatch.setattr(main, "get_settings", lambda: Settings(whatsapp_verify_token="tok"))
    q = {"hub.mode": "subscribe", "hub.challenge": "42"}
    ok = client.get("/webhook", params={**q, "hub.verify_token": "tok"})
    assert ok.status_code == 200 and ok.text == "42"
    assert client.get("/webhook", params={**q, "hub.verify_token": "nope"}).status_code == 403


def test_webhook_verify_refuses_when_token_unset(client, monkeypatch):
    import app.main as main
    from app.config import Settings
    monkeypatch.setattr(main, "get_settings", lambda: Settings(whatsapp_verify_token=""))
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "42"})
    assert r.status_code == 403


def test_image_in_received_out_then_ledger_row(client):
    r = client.post("/webhook", json=image_payload())
    assert r.status_code == 200
    assert client.sent[0][1].startswith("📥 Received")
    assert "Posted" in client.sent[1][1]
    assert len(client.store.ledger) == 1


def test_webhook_retry_processed_once(client):
    client.post("/webhook", json=image_payload("wamid.9"))
    client.post("/webhook", json=image_payload("wamid.9"))
    assert len(client.store.bills) == 1
    assert len(client.sent) == 2


def test_text_message_gets_help(client):
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.t", "from": "919800000000", "type": "text", "text": {"body": "hi"}}]}}]}]}
    client.post("/webhook", json=payload)
    assert "Munshi" in client.sent[0][1]


def test_status_updates_ignored(client):
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "read"}]}}]}]}
    assert client.post("/webhook", json=payload).status_code == 200
    assert client.sent == []


def test_signature_checked_when_secret_set(client, monkeypatch):
    from app import whatsapp
    from app.config import Settings
    s = Settings(whatsapp_app_secret="shh")
    monkeypatch.setattr(whatsapp, "get_settings", lambda: s)
    body = json.dumps(image_payload("wamid.s")).encode()
    assert client.post("/webhook", content=body, headers={"Content-Type": "application/json"}).status_code == 401
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    ok = client.post("/webhook", content=body, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert ok.status_code == 200


def test_signature_ignores_whitespace_around_secret(client, monkeypatch, caplog):
    from app import whatsapp
    from app.config import Settings
    monkeypatch.setattr(whatsapp, "get_settings", lambda: Settings(whatsapp_app_secret=" shh\n"))
    body = json.dumps(image_payload("wamid.w")).encode()
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    ok = client.post("/webhook", content=body, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert ok.status_code == 200

    bad = "sha256=" + hmac.new(b"other", body, hashlib.sha256).hexdigest()
    with caplog.at_level("WARNING"):
        r = client.post("/webhook", content=body,
                        headers={"Content-Type": "application/json", "X-Hub-Signature-256": bad})
    assert r.status_code == 401
    assert "has 3 chars" in caplog.text and whatsapp.secret_fingerprint("shh") in caplog.text
    assert "had spaces/newlines" in caplog.text and "shh" not in caplog.text


def test_whatsapp_token_cleaned_of_paste_noise(monkeypatch):
    from app import whatsapp
    from app.config import Settings
    for raw in ("EAAtoken", " EAAtoken\n", "Bearer EAAtoken", "Bearer EAAtoken \n"):
        monkeypatch.setattr(whatsapp, "get_settings", lambda raw=raw: Settings(whatsapp_token=raw))
        assert whatsapp._auth() == {"Authorization": "Bearer EAAtoken"}


def text_payload(body, mid="wamid.txt"):
    return {"entry": [{"changes": [{"value": {"messages": [
        {"id": mid, "from": "919800000000", "type": "text", "text": {"body": body}}]}}]}]}


def test_itc_command_replies_with_at_risk_figure(client):
    from app.demo import seed_demo_ledger
    seed_demo_ledger(client.store)
    client.post("/webhook", json=text_payload("ITC"))
    assert "₹4,320.00 GST credit at risk" in client.sent[-1][1]


def test_nudge_command_sends_one_message_per_supplier(client):
    from app.demo import seed_demo_ledger
    seed_demo_ledger(client.store)
    client.post("/webhook", json=text_payload("nudge"))
    assert len(client.sent) == 4  # header + 3 suppliers
    assert "Kaveri Biscuits Distributors" in client.sent[1][1]


def test_reconcile_api(client):
    from app.demo import seed_demo_ledger
    seed_demo_ledger(client.store)
    body = client.get("/api/reconcile").json()
    assert body["itc_at_risk"] == "4320.00" and len(body["nudges"]) == 3 and body["simulated"] is True



def test_webhook_outcomes_recorded(client, monkeypatch):
    from app import whatsapp
    from app.config import Settings
    whatsapp.EVENTS.clear()
    monkeypatch.setattr(whatsapp, "get_settings", lambda: Settings(whatsapp_app_secret="shh"))
    body = json.dumps(text_payload("hi", mid="wamid.st")).encode()
    client.post("/webhook", content=body, headers={"Content-Type": "application/json"})
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    client.post("/webhook", content=body, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    ev = list(whatsapp.EVENTS)
    assert [e["kind"] for e in ev] == ["webhook_rejected", "webhook_ok", "message_received"]
    assert ev[0]["reason"] == "no signature header"
    assert ev[2] == {**ev[2], "type": "text", "sender": "…0000"}


def test_send_failure_recorded_with_meta_error(monkeypatch):
    from app import whatsapp
    from app.config import Settings
    whatsapp.EVENTS.clear()

    class Resp:
        status_code, text = 400, '{"error":{"code":131030,"message":"Recipient not in allowed list"}}'
        def raise_for_status(self): raise RuntimeError("400")
    monkeypatch.setattr(whatsapp, "get_settings", lambda: Settings(whatsapp_token="EAAx", whatsapp_phone_number_id="1"))
    monkeypatch.setattr(whatsapp.httpx, "post", lambda *a, **k: Resp())
    with pytest.raises(RuntimeError):
        whatsapp.send_text("919800001234", "hello")
    e = whatsapp.EVENTS[-1]
    assert e["kind"] == "send_failed" and e["to"] == "…1234" and "131030" in e["error"]
    assert "EAAx" not in json.dumps(list(whatsapp.EVENTS))


def test_whatsapp_status_endpoint(client, monkeypatch):
    from app import whatsapp
    whatsapp.EVENTS.clear()
    whatsapp.note("sent", to="…1234")
    monkeypatch.setattr(whatsapp, "check_token", lambda: {"ok": True})
    r = client.get("/api/whatsapp/status").json()
    assert r["token_check"] == {"ok": True} and r["events"][0]["kind"] == "sent"
