"""The demo bill photos' expected outcomes hold with the real validators and dedupe.

Offline: a fake extractor returns exactly what is printed on each bill (from expected.json), so this
tests our checks, not Gemini. scripts/check_bills.py runs the same folder with real Gemini.
"""
from datetime import date
from pathlib import Path

from app.billcheck import compare, load_expected, run_folder
from app.models import BillExtraction, FieldConfidence

DEMO = Path(__file__).resolve().parents[1] / "fixtures" / "bills" / "demo"
BUYER = "29ABRPS4821K1ZW"
SURE = FieldConfidence(supplier_name=0.95, supplier_gstin=0.95, invoice_number=0.95,
                       invoice_date=0.95, taxable_value=0.95, total_amount=0.95)


class PrintedFields:
    """Returns each bill's printed fields in file-name order."""
    def __init__(self, spec):
        self.queue = [b["fields"] for _, b in sorted(spec["bills"].items())]

    def __call__(self, image, mime_type):
        return BillExtraction(**self.queue.pop(0), confidence=SURE)


def test_demo_bills_give_expected_outcomes():
    spec = load_expected(DEMO)
    assert len(spec["bills"]) == 4
    outcomes = run_folder(DEMO, PrintedFields(spec), BUYER, today=date(2026, 12, 11))
    assert [o.file for o in outcomes] == sorted(spec["bills"])
    for o in outcomes:
        assert o.ok, (o.file, o.problems, o.issues)
    assert [o.status for o in outcomes] == ["posted", "review", "duplicate", "review"]


def test_demo_bills_do_not_touch_november_itc():
    """New demo bills are dated December, so the Rs 4,320 figure holds after they are posted."""
    for name, b in load_expected(DEMO)["bills"].items():
        if b["status"] == "posted":
            assert b["fields"]["invoice_date"].startswith("2026-12"), name


def test_compare_flags_misreads():
    exp = {"status": "posted", "issues": [], "fields": {"supplier_gstin": "29AAMFM4417K1ZU",
                                                        "invoice_number": "MPS/26-27/1187", "total_amount": "13356.00"}}
    good = {"supplier_gstin": "29aamfm4417k1zu", "invoice_number": "MPS 26-27 1187", "total_amount": 13356}
    assert compare(exp, "posted", [], good) == []
    bad = {**good, "total_amount": 13365}
    problems = compare(exp, "review", ["total_mismatch"], bad)
    assert any("status review" in p for p in problems)
    assert any("total_amount" in p for p in problems)
    assert compare({"issues": ["gstin_invalid"]}, "review", [], good) == ["expected issue(s) not raised: gstin_invalid"]
