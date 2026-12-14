from datetime import date

import pytest

from app.models import BillExtraction, FieldConfidence, TaxLine
from app.validators import (
    dedupe_key,
    find_duplicate,
    find_near_duplicate_image,
    gstin_check_char,
    normalize_invoice_number,
    validate_bill,
    validate_gstin,
    check_tax_math,
    fill_tax_totals_from_lines,
)

# Real, publicly listed GSTINs (checksum verified against the portal algorithm).
KA_BUYER = "29AAGCB7383J1Z4"      # Karnataka
MH_SUPPLIER = "27AAPFU0939F1ZV"   # Maharashtra
TN_SUPPLIER = "33AAACH7409R1Z8"   # Tamil Nadu


def make_gstin(state: str, pan: str, entity: str = "1") -> str:
    body = f"{state}{pan}{entity}Z"
    return body + gstin_check_char(body)


KA_SUPPLIER = make_gstin("29", "ABCDE1234F")

HIGH = FieldConfidence(supplier_name=0.95, supplier_gstin=0.95, invoice_number=0.95,
                       invoice_date=0.95, taxable_value=0.95, total_amount=0.95)


def bill(**kw) -> BillExtraction:
    base = dict(supplier_name="Sri Lakshmi Traders", supplier_gstin=KA_SUPPLIER,
                invoice_number="SLT/26-27/0042", invoice_date="2026-11-20",
                tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, cgst=900, sgst=900)],
                taxable_value=10000, cgst=900, sgst=900, total_amount=11800, confidence=HIGH)
    base.update(kw)
    return BillExtraction(**base)


# ---------------------------------------------------------------- GSTIN

@pytest.mark.parametrize("g", [KA_BUYER, MH_SUPPLIER, TN_SUPPLIER, KA_SUPPLIER, "27aapfu0939f1zv", "27 AAPFU 0939 F1ZV"])
def test_valid_gstin_accepted(g):
    assert validate_gstin(g) == (True, "ok")


def test_bad_checksum_rejected():
    assert validate_gstin("27AAPFU0939F1ZW") == (False, "checksum mismatch")


def test_one_char_ocr_slip_caught():
    # O read instead of 0 in the PAN digits: format breaks.
    assert validate_gstin("27AAPFU0O39F1ZV")[0] is False
    # 8 read instead of 3 in the digits: format fine, checksum catches it.
    assert validate_gstin("27AAPFU0989F1ZV") == (False, "checksum mismatch")


@pytest.mark.parametrize("g,reason", [
    (None, "missing"),
    ("", "missing"),
    ("27AAPFU0939F1Z", "length 14, expected 15"),
    ("27AAPFU0939F1XV", "format invalid"),
    ("99AAPFU0939F1ZV", None),  # 99 is a real special code; checksum decides
    ("45AAPFU0939F1ZV", "unknown state code 45"),
])
def test_gstin_reasons(g, reason):
    ok, why = validate_gstin(g)
    if reason is None:
        assert why in ("ok", "checksum mismatch")
    else:
        assert not ok and why == reason


# ---------------------------------------------------------------- tax math

def test_intra_state_correct_bill_has_no_issues():
    assert check_tax_math(bill(), KA_BUYER) == []


def test_intra_state_wrong_tax_flagged():
    b = bill(tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, cgst=800, sgst=800)],
             cgst=800, sgst=800, total_amount=11600)
    codes = [i.code for i in check_tax_math(b, KA_BUYER)]
    assert codes == ["tax_mismatch"]


def test_inter_state_needs_igst():
    good = bill(supplier_gstin=MH_SUPPLIER,
                tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, igst=1800)],
                cgst=None, sgst=None, igst=1800, total_amount=11800)
    assert check_tax_math(good, KA_BUYER) == []

    wrong = bill(supplier_gstin=MH_SUPPLIER)  # charges CGST+SGST across states
    assert [i.code for i in check_tax_math(wrong, KA_BUYER)] == ["tax_mismatch"]


def test_same_state_charging_igst_flagged():
    b = bill(tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, igst=1800)],
             cgst=None, sgst=None, igst=1800)
    assert [i.code for i in check_tax_math(b, KA_BUYER)] == ["tax_type_mismatch"]


def test_paise_rounding_within_tolerance():
    # 5% of 1234.57 = 61.7285 -> CGST/SGST 30.86 each; bill rounds to 30.86 and 30.87.
    b = bill(tax_lines=[TaxLine(rate_percent=5, taxable_value=1234.57, cgst=30.86, sgst=30.87)],
             taxable_value=1234.57, cgst=30.86, sgst=30.87, total_amount=1296.30)
    assert check_tax_math(b, KA_BUYER) == []


def test_grand_total_rounded_to_rupee_accepted():
    b = bill(tax_lines=[TaxLine(rate_percent=5, taxable_value=1234.57, cgst=30.86, sgst=30.86)],
             taxable_value=1234.57, cgst=30.86, sgst=30.86, total_amount=1296)
    assert check_tax_math(b, KA_BUYER) == []


def test_total_mismatch_flagged():
    b = bill(total_amount=12800)
    assert [i.code for i in check_tax_math(b, KA_BUYER)] == ["total_mismatch"]


def test_multi_rate_bill():
    b = bill(tax_lines=[TaxLine(rate_percent=5, taxable_value=2000, cgst=50, sgst=50),
                        TaxLine(rate_percent=18, taxable_value=3000, cgst=270, sgst=270)],
             taxable_value=5000, cgst=320, sgst=320, total_amount=5640)
    assert check_tax_math(b, KA_BUYER) == []


# Shape of fixtures/bills/demo/01_clean.png as gemini-3.8-flash reads it: lines right, bill-level tax null.
TWO_RATE_LINES = [TaxLine(rate_percent=5, taxable_value=8000, cgst=200, sgst=200),
                  TaxLine(rate_percent=18, taxable_value=4200, cgst=378, sgst=378)]


def test_missing_bill_level_tax_filled_from_lines():
    b = bill(tax_lines=TWO_RATE_LINES, taxable_value=12200, cgst=None, sgst=None, igst=None,
             total_amount=13356)
    filled = fill_tax_totals_from_lines(b)
    assert (filled.cgst, filled.sgst, filled.igst) == (578.0, 578.0, None)
    assert "CGST, SGST" in filled.notes
    assert check_tax_math(filled, KA_BUYER) == []
    assert b.cgst is None  # the original is not modified


def test_inter_state_igst_filled_from_lines():
    b = bill(supplier_gstin=MH_SUPPLIER, tax_lines=[TaxLine(rate_percent=18, taxable_value=10000, igst=1800)],
             cgst=None, sgst=None, igst=None)
    filled = fill_tax_totals_from_lines(b)
    assert (filled.cgst, filled.sgst, filled.igst) == (None, None, 1800.0)
    assert check_tax_math(filled, KA_BUYER) == []


def test_read_bill_level_tax_never_overwritten():
    # Header CGST read as 500: the fallback must not hide the disagreement with the lines.
    b = bill(tax_lines=TWO_RATE_LINES, taxable_value=12200, cgst=500, sgst=None, total_amount=13356)
    filled = fill_tax_totals_from_lines(b)
    assert (filled.cgst, filled.sgst) == (500.0, 578.0)
    assert [i.code for i in check_tax_math(filled, KA_BUYER)] == ["total_mismatch"]


def test_fill_without_lines_leaves_bill_unchanged():
    b = bill(tax_lines=[], cgst=None, sgst=None)
    assert fill_tax_totals_from_lines(b) is b
    assert [i.code for i in check_tax_math(b, KA_BUYER)] == ["total_mismatch"]


def test_lines_not_summing_to_taxable_flagged():
    b = bill(taxable_value=11000, total_amount=12800)
    assert "taxable_sum_mismatch" in [i.code for i in check_tax_math(b, KA_BUYER)]


def test_invalid_rate_flagged():
    b = bill(tax_lines=[TaxLine(rate_percent=15, taxable_value=10000, cgst=750, sgst=750)],
             cgst=750, sgst=750, total_amount=11500)
    assert "unknown_rate" in [i.code for i in check_tax_math(b, KA_BUYER)]


def test_legacy_12_percent_after_cutover_flagged_but_math_checked():
    b = bill(tax_lines=[TaxLine(rate_percent=12, taxable_value=10000, cgst=600, sgst=600)],
             cgst=600, sgst=600, total_amount=11200)
    assert [i.code for i in check_tax_math(b, KA_BUYER)] == ["legacy_rate"]
    old = bill(invoice_date="2025-08-01",
               tax_lines=[TaxLine(rate_percent=12, taxable_value=10000, cgst=600, sgst=600)],
               cgst=600, sgst=600, total_amount=11200)
    assert check_tax_math(old, KA_BUYER) == []


# ---------------------------------------------------------------- duplicates

@pytest.mark.parametrize("a,b", [
    ("SLT/26-27/0042", "slt 26 27 42"),
    ("INV-001", "INV001"),
    ("INV-001", "inv/1"),
])
def test_invoice_number_normalisation_collides(a, b):
    assert normalize_invoice_number(a) == normalize_invoice_number(b)


def test_different_invoices_do_not_collide():
    assert normalize_invoice_number("INV-101") != normalize_invoice_number("INV-110")


def test_duplicate_caught_on_gstin_invoice_amount():
    k1 = dedupe_key(KA_SUPPLIER, "SLT/26-27/0042", 11800)
    k2 = dedupe_key(KA_SUPPLIER.lower(), "SLT 26-27 42", "11,800.00")
    assert k1 == k2
    assert find_duplicate(k2, [k1])


def test_same_invoice_different_amount_is_not_duplicate():
    k1 = dedupe_key(KA_SUPPLIER, "SLT/26-27/0042", 11800)
    k2 = dedupe_key(KA_SUPPLIER, "SLT/26-27/0042", 11900)
    assert not find_duplicate(k2, [k1])


def test_same_invoice_other_supplier_is_not_duplicate():
    assert dedupe_key(KA_SUPPLIER, "42", 100) != dedupe_key(MH_SUPPLIER, "42", 100)


def test_incomplete_key_is_none_and_never_matches():
    assert dedupe_key(None, "42", 100) is None
    assert not find_duplicate(None, ["anything"])


def test_image_near_duplicate():
    existing = [("bill-1", "ffffffffffffffff"), ("bill-2", "0000000000000000")]
    assert find_near_duplicate_image("fffffffffffffff0", existing, max_distance=6) == "bill-1"
    assert find_near_duplicate_image("0f0f0f0f0f0f0f0f", existing, max_distance=6) is None


# ---------------------------------------------------------------- whole bill

TODAY = date(2026, 12, 11)


def test_clean_bill_passes():
    assert validate_bill(bill(), KA_BUYER, TODAY) == []


def test_low_confidence_goes_to_review():
    b = bill(confidence=HIGH.model_copy(update={"total_amount": 0.4}))
    issues = validate_bill(b, KA_BUYER, TODAY)
    assert [(i.code, i.field) for i in issues] == [("low_confidence", "total_amount")]


def test_wrong_gstin_flagged():
    issues = validate_bill(bill(supplier_gstin="29ABCDE1234F1ZX"), KA_BUYER, TODAY)
    assert "gstin_invalid" in [i.code for i in issues]


def test_missing_gstin_means_no_itc():
    issues = validate_bill(bill(supplier_gstin=None), KA_BUYER, TODAY)
    assert "gstin_missing" in [i.code for i in issues]


def test_future_date_flagged():
    issues = validate_bill(bill(invoice_date="2027-01-05"), KA_BUYER, TODAY)
    assert [i.code for i in issues] == ["date_future"]


def test_estimate_not_tax_invoice_flagged():
    issues = validate_bill(bill(is_tax_invoice=False), KA_BUYER, TODAY)
    assert [i.code for i in issues] == ["not_tax_invoice"]
