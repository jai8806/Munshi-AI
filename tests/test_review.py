from datetime import date

from app import review
from app.db import MemoryStore
from app.models import TaxLine
from app.pipeline import process_bill
from tests.test_pipeline import FakeExtractor, extraction, png
from tests.test_validators import HIGH, KA_BUYER, KA_SUPPLIER

TODAY = date(2026, 12, 11)


def in_review(store, seed=1, **kw):
    r = process_bill(png(seed), "image/png", store=store, extractor=FakeExtractor(extraction(**kw)),
                     buyer_gstin=KA_BUYER, wa_from="919800000000", today=TODAY)
    assert r.status == "review"
    return r.bill_id


def approve(store, bill_id, **kw):
    return review.approve(store, bill_id, actor="ca@test", buyer_gstin=KA_BUYER, today=TODAY, **kw)


def test_fixing_a_misread_total_posts_the_bill():
    store = MemoryStore()
    bid = in_review(store, total_amount=18800, confidence=HIGH.model_copy(update={"total_amount": 0.4}))
    out = approve(store, bid, edits={"total_amount": "11800"})
    assert out.ok and out.status == "posted"
    assert store.ledger[0]["total_amount"] == "11800.00" and store.ledger[0]["itc_eligible"] is True
    assert store.open_review_items() == []
    assert store.audit_log[-1]["actor"] == "ca@test" and store.audit_log[-1]["action"] == "approved"


def test_approve_without_fix_is_refused_with_reasons():
    store = MemoryStore()
    bid = in_review(store, total_amount=18800)
    out = approve(store, bid)
    assert not out.ok and "total_mismatch" in [i.code for i in out.issues]
    assert store.ledger == [] and len(store.open_review_items()) == 1


def test_low_confidence_alone_clears_once_a_human_confirms():
    store = MemoryStore()
    bid = in_review(store, confidence=HIGH.model_copy(update={"invoice_date": 0.3}))
    assert approve(store, bid).ok


def test_override_posts_but_records_issues_and_no_itc_for_bad_gstin():
    store = MemoryStore()
    bid = in_review(store, supplier_gstin="29ABCDE1234F1ZX")
    out = approve(store, bid, override=True, note="supplier confirmed on phone")
    assert out.ok and "no ITC" in out.message
    assert store.ledger[0]["itc_eligible"] is False
    assert "gstin_invalid" in store.audit_log[-1]["detail"]["overridden"]


def test_fixing_gstin_restores_itc():
    store = MemoryStore()
    bid = in_review(store, supplier_gstin="29ABCDE1234F1ZX")
    assert approve(store, bid, edits={"supplier_gstin": KA_SUPPLIER}).ok
    assert store.ledger[0]["itc_eligible"] is True


def test_edited_amounts_with_rate_rechecks_tax():
    store = MemoryStore()
    bid = in_review(store, total_amount=18800)
    bad = approve(store, bid, edits={"taxable_value": "10000", "cgst": "800", "sgst": "800",
                                     "total_amount": "11600"}, rate_percent=18)
    assert not bad.ok and "tax_mismatch" in [i.code for i in bad.issues]
    good = approve(store, bid, edits={"taxable_value": "10000", "cgst": "900", "sgst": "900",
                                      "total_amount": "11800"}, rate_percent=18)
    assert good.ok


def test_duplicate_cannot_be_overridden():
    store = MemoryStore()
    process_bill(png(1), "image/png", store=store, extractor=FakeExtractor(extraction()),
                 buyer_gstin=KA_BUYER, today=TODAY)
    # Same bill misread as a different invoice no. -> review; accountant "corrects" it into the posted one.
    bid = in_review(store, seed=2, invoice_number="SLT/26-27/0043",
                    confidence=HIGH.model_copy(update={"invoice_number": 0.3}))
    out = approve(store, bid, edits={"invoice_number": "SLT/26-27/0042"}, override=True)
    assert not out.ok and out.issues[0].code == "duplicate"
    assert len(store.ledger) == 1


def test_reject():
    store = MemoryStore()
    bid = in_review(store, is_tax_invoice=False)
    out = review.reject(store, bid, actor="ca@test", reason="estimate, not a bill")
    assert out.ok and store.bills[bid]["status"] == "rejected" and store.ledger == []
    assert store.open_review_items() == []


def test_cannot_act_on_posted_bill():
    store = MemoryStore()
    r = process_bill(png(1), "image/png", store=store, extractor=FakeExtractor(extraction()),
                     buyer_gstin=KA_BUYER, today=TODAY)
    assert not approve(store, r.bill_id).ok
    assert not review.reject(store, r.bill_id, actor="x", reason="y").ok


# ---------------------------------------------------------------- API

def test_api_review_flow_and_owner_notified(client):
    client.store.bills.clear()
    bid = in_review(client.store, total_amount=18800)
    items = client.get("/api/review").json()
    assert len(items) == 1 and items[0]["bill"]["id"] == bid
    assert client.get(f"/api/bills/{bid}/image").headers["content-type"] == "image/png"

    bad = client.post(f"/api/review/{bid}/approve", json={"actor": "ca"}).json()
    assert bad["ok"] is False and bad["issues"]
    ok = client.post(f"/api/review/{bid}/approve", json={"actor": "ca", "edits": {"total_amount": "11800"}}).json()
    assert ok["ok"] is True
    assert "posted it to your ledger" in client.sent[-1][1]
    assert client.get("/api/summary").json()["bills"] == {"posted": 1}


def test_api_token_enforced(client, monkeypatch):
    import app.api as api
    from app.config import Settings
    monkeypatch.setattr(api, "get_settings", lambda: Settings(api_token="s3cret"))
    assert client.get("/api/ledger").status_code == 401
    assert client.get("/api/ledger", headers={"X-API-Key": "s3cret"}).status_code == 200
    # The WhatsApp webhook is not behind the API token.
    assert client.post("/webhook", json={"entry": []}).status_code == 200
