"""Flow 3. The headline figure must match a hand calculation to the rupee:

  Kaveri Biscuits (not filed)    12,000 x 18% = 2,160
  Ganesh Plastics (not filed)     8,000 x 18% = 1,440  (IGST, Maharashtra)
  Nandini Dairy (value mismatch)  books 24,000 x 5% = 1,200, 2B 9,600 x 5% = 480 -> 720
                                                   -----
  ITC at risk                                       4,320
  Book ITC 1,800 + 1,000 + 300 + 2,160 + 1,440 + 1,200 + 2,700 = 10,600 -> safe 6,280
  Coastal Spices in 2B but not in books: 1,800 x 5% = 90
"""
import json
from decimal import Decimal

import pytest

from app.db import MemoryStore
from app.demo import DEMO_LEDGER, run_reconciliation, seed_demo_ledger
from app.reconcile import (
    all_nudges,
    books_from_ledger,
    load_gstr2b,
    owner_summary,
    reconcile,
)
from app.validators import validate_gstin

D = Decimal


@pytest.fixture
def result():
    store = MemoryStore()
    seed_demo_ledger(store)
    return run_reconciliation(store)


def test_headline_matches_hand_calculation(result):
    assert result.period == "112026"
    assert result.book_itc == D("10600.00")
    assert result.itc_at_risk == D("4320.00")
    assert result.itc_safe == D("6280.00")
    assert result.not_in_books_itc == D("90.00")


def test_supplier_breakup(result):
    got = [(s.supplier_name, s.at_risk, {l.status for l in s.lines}) for s in result.by_supplier]
    assert got == [
        ("Kaveri Biscuits Distributors", D("2160.00"), {"supplier_not_filed"}),
        ("Ganesh Plastics", D("1440.00"), {"supplier_not_filed"}),
        ("Nandini Dairy Agency", D("720.00"), {"value_mismatch"}),
    ]


def test_invoice_number_format_difference_still_matches(result):
    msw = next(l for l in result.lines if l.supplier_name == "Mysore Soaps Wholesale")
    assert msw.status == "matched" and msw.at_risk == 0


def test_status_counts(result):
    counts = {}
    for l in result.lines:
        counts[l.status] = counts.get(l.status, 0) + 1
    assert counts == {"matched": 4, "supplier_not_filed": 2, "value_mismatch": 1, "not_in_books": 1}


def test_fixture_gstins_are_checksum_valid():
    _, _, twob = load_gstr2b()
    ledger = json.loads(DEMO_LEDGER.read_text())
    gstins = {i.supplier_gstin for i in twob} | {e["supplier_gstin"] for e in ledger["entries"]}
    gstins.add(ledger["business"]["gstin"])
    assert all(validate_gstin(g)[0] for g in gstins), gstins


def test_fixture_bills_pass_their_own_tax_math():
    ledger = json.loads(DEMO_LEDGER.read_text())
    for e in ledger["entries"]:
        tax = D(e["cgst"]) + D(e["sgst"]) + D(e["igst"]) + D(e["cess"])
        assert D(e["taxable_value"]) + tax == D(e["total_amount"]), e["invoice_number"]


def test_owner_summary_text(result):
    text = owner_summary(result)
    assert "₹4,320.00 GST credit at risk for Nov 2026" in text
    assert "Kaveri Biscuits Distributors: ₹2,160.00 (hasn't uploaded your bill)" in text
    assert "Nandini Dairy Agency: ₹720.00 (uploaded ₹9,600.00 instead of ₹24,000.00)" in text
    assert "₹6,280.00 matched and safe" in text
    assert "₹90.00 credit" in text and "CS/0456" in text
    assert "SIMULATED" in text


def test_nudges_carry_computed_numbers(result):
    nudges = dict((s.supplier_name, t) for s, t in all_nudges(result, "Sharma Kirana", "29ABRPS4821K1ZW"))
    assert set(nudges) == {"Kaveri Biscuits Distributors", "Ganesh Plastics", "Nandini Dairy Agency"}
    assert "KBD/2026/311" in nudges["Kaveri Biscuits Distributors"]
    assert "₹2,160.00" in nudges["Kaveri Biscuits Distributors"]
    assert "Nov 2026" in nudges["Kaveri Biscuits Distributors"]
    assert "dated 08-11-2026" in nudges["Kaveri Biscuits Distributors"]
    assert "₹9,600.00" in nudges["Nandini Dairy Agency"] and "₹24,000.00" in nudges["Nandini Dairy Agency"]


def test_seeding_is_idempotent():
    store = MemoryStore()
    assert seed_demo_ledger(store) == 7
    assert seed_demo_ledger(store) == 0
    assert len(store.ledger) == 7


def test_resending_a_seeded_bill_is_caught_as_duplicate():
    from app.pipeline import process_bill
    from tests.test_pipeline import FakeExtractor, extraction, png
    from app.models import TaxLine
    store = MemoryStore()
    seed_demo_ledger(store)
    kaveri = extraction(supplier_name="Kaveri Biscuits Distributors", supplier_gstin="29AAJFK5096R1Z8",
                        invoice_number="KBD/2026/311", invoice_date="2026-11-08",
                        tax_lines=[TaxLine(rate_percent=18, taxable_value=12000, cgst=1080, sgst=1080)],
                        taxable_value=12000, cgst=1080, sgst=1080, total_amount=14160)
    r = process_bill(png(3), "image/png", store=store, extractor=FakeExtractor(kaveri),
                     buyer_gstin="29ABRPS4821K1ZW")
    assert r.status == "duplicate"


def test_bill_posted_on_whatsapp_flows_into_reconciliation():
    """Coastal Spices' bill arrives on WhatsApp -> it's in the books -> no longer 'not in books'."""
    from app.pipeline import process_bill
    from app.models import TaxLine
    from tests.test_pipeline import FakeExtractor, extraction, png
    store = MemoryStore()
    seed_demo_ledger(store)
    coastal = extraction(supplier_name="Coastal Spices", supplier_gstin="29AAFFC8853B1ZE",
                         invoice_number="CS/0456", invoice_date="2026-11-26",
                         tax_lines=[TaxLine(rate_percent=5, taxable_value=1800, cgst=45, sgst=45)],
                         taxable_value=1800, cgst=45, sgst=45, total_amount=1890)
    from datetime import date
    r = process_bill(png(4), "image/png", store=store, extractor=FakeExtractor(coastal),
                     buyer_gstin="29ABRPS4821K1ZW", today=date(2026, 12, 11))
    assert r.status == "posted"
    after = run_reconciliation(store)
    assert after.not_in_books_itc == 0
    assert after.book_itc == D("10690.00") and after.itc_at_risk == D("4320.00")


# ---------------------------------------------------------------- edge cases

def inv(**kw):
    base = {"supplier_gstin": "29AAKFS7310M1ZO", "supplier_name": "X", "invoice_number": "A1",
            "entry_date": "2026-11-03", "taxable_value": "1000", "cgst": "90", "sgst": "90",
            "igst": "0", "cess": "0", "total_amount": "1180"}
    base.update(kw)
    return base


def twob_doc(*invs, ctin="29AAKFS7310M1ZO"):
    return {"data": {"gstin": "29ABRPS4821K1ZW", "rtnprd": "112026",
                     "docdata": {"b2b": [{"ctin": ctin, "trdnm": "X", "inv": list(invs)}]}}}


def twob_inv(**kw):
    base = {"inum": "A1", "dt": "03-11-2026", "val": 1180, "txval": 1000, "igst": 0, "cgst": 90,
            "sgst": 90, "cess": 0, "itcavl": "Y", "rsn": ""}
    base.update(kw)
    return base


def run(ledger, doc):
    _, period, twob = load_gstr2b(doc)
    return reconcile(books_from_ledger(ledger, period), twob, period)


def test_supplier_filed_but_invoice_missing_is_not_in_2b():
    r = run([inv(), inv(invoice_number="A2")], twob_doc(twob_inv()))
    assert [l.status for l in r.lines] == ["matched", "not_in_2b"]
    assert r.itc_at_risk == D("180.00")


def test_misread_invoice_number_matches_on_date_and_amount():
    r = run([inv(invoice_number="A7")], twob_doc(twob_inv(inum="A1")))
    assert r.lines[0].status == "matched" and "A1" in r.lines[0].note


def test_itc_not_available_in_2b_is_at_risk():
    r = run([inv()], twob_doc(twob_inv(itcavl="N", rsn="P")))
    assert r.lines[0].status == "itc_not_available" and r.itc_at_risk == D("180.00")


def test_2b_higher_than_bill_is_not_risk_but_noted():
    r = run([inv()], twob_doc(twob_inv(txval=1100, cgst=99, sgst=99, val=1298)))
    assert r.lines[0].status == "matched" and r.itc_at_risk == 0
    assert "more tax" in r.lines[0].note


def test_other_month_bills_excluded():
    r = run([inv(), inv(invoice_number="B9", entry_date="2026-10-28")], twob_doc(twob_inv()))
    assert len(r.lines) == 1 and r.itc_at_risk == 0


def test_rounding_within_tolerance_is_matched():
    r = run([inv()], twob_doc(twob_inv(cgst=89.5, sgst=90)))
    assert r.lines[0].status == "matched"


def test_all_clear_summary():
    r = run([inv()], twob_doc(twob_inv()))
    assert owner_summary(r).startswith("✅ All ₹180.00 GST credit for Nov 2026 matches")
    assert all_nudges(r, "S", "G") == []


def test_alternate_wrapper_without_docdata():
    doc = {"data": {"gstin": "29ABRPS4821K1ZW", "rtnprd": "112026",
                    "b2b": [{"ctin": "29AAKFS7310M1ZO", "trdnm": "X", "inv": [twob_inv()]}]}}
    assert run([inv()], doc).lines[0].status == "matched"
