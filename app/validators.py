"""Deterministic checks. No LLM here: every number is computed in Python with Decimal."""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Optional

from app import rules
from app.models import PAISE, BillExtraction, Issue, inr, money

GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# 2-digit state code, 10-char PAN, entity number, 'Z' (default), checksum.
GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


# ---------------------------------------------------------------- GSTIN

def normalize_gstin(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    return re.sub(r"[\s\-.]", "", raw).upper() or None


def gstin_check_char(first14: str) -> str:
    """Mod-36 checksum used by the GST portal (Luhn mod N variant)."""
    total = 0
    for i, ch in enumerate(first14):
        product = GSTIN_CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return GSTIN_CHARS[(36 - total % 36) % 36]


def validate_gstin(raw: Optional[str]) -> tuple[bool, str]:
    """Return (ok, reason). Format and checksum only: it does not prove the GSTIN is active."""
    gstin = normalize_gstin(raw)
    if not gstin:
        return False, "missing"
    if len(gstin) != 15:
        return False, f"length {len(gstin)}, expected 15"
    if not GSTIN_PATTERN.match(gstin):
        return False, "format invalid"
    state = int(gstin[:2])
    if not (1 <= state <= 38 or state == 97 or state == 99):
        return False, f"unknown state code {gstin[:2]}"
    expected = gstin_check_char(gstin[:14])
    if gstin[14] != expected:
        return False, "checksum mismatch"
    return True, "ok"


def state_code(gstin: Optional[str]) -> Optional[str]:
    g = normalize_gstin(gstin)
    return g[:2] if g and len(g) >= 2 and g[:2].isdigit() else None


# ---------------------------------------------------------------- tax math

def _d(v) -> Decimal:
    m = money(v)
    return m if m is not None else Decimal("0.00")


def _close(a: Decimal, b: Decimal, tol: Decimal) -> bool:
    return abs(a - b) <= tol


def expected_tax(taxable: Decimal, rate_percent: Decimal) -> Decimal:
    return (taxable * rate_percent / Decimal(100)).quantize(PAISE, rounding=ROUND_HALF_UP)


def check_rate(rate: Decimal, invoice_date: Optional[str]) -> Optional[Issue]:
    if rate in rules.valid_rates():
        return None
    if rate in rules.legacy_rates():
        cutoff = rules.load_rules()["gst_rates"]["legacy_until"]
        if invoice_date and invoice_date > cutoff:
            return Issue("legacy_rate", f"{rate}% is a pre-Sep-2025 slab; check the item's current rate", "tax_lines")
        return None
    return Issue("unknown_rate", f"{rate}% is not a GST rate", "tax_lines")


def fill_tax_totals_from_lines(bill: BillExtraction) -> BillExtraction:
    """Fill bill-level CGST/SGST/IGST left empty by the model with the sum of its tax lines.

    Some models read every per-rate line but leave the bill-level tax fields null; the total
    check and the ledger row would then see zero tax. A field that was read is never overwritten,
    so a printed total that disagrees with the lines still fails check_tax_math. Each line is
    still checked against its rate there.
    """
    filled: dict = {}
    for name in ("cgst", "sgst", "igst"):
        if getattr(bill, name) is not None:
            continue
        values = [money(getattr(line, name)) for line in bill.tax_lines]
        values = [v for v in values if v is not None]
        if values:
            filled[name] = float(sum(values, Decimal("0.00")))
    if not filled:
        return bill
    note = f"{', '.join(n.upper() for n in filled)} total(s) not read; filled from tax lines"
    notes = f"{bill.notes}; {note}" if bill.notes else note
    return bill.model_copy(update={**filled, "notes": notes})


def check_tax_math(bill: BillExtraction, buyer_gstin: Optional[str]) -> list[Issue]:
    """Taxable x rate = tax per line; lines sum to totals; totals add up to the grand total.

    Intra-state (supplier and buyer in the same state): CGST = SGST = half the tax.
    Inter-state: IGST = full tax.
    """
    issues: list[Issue] = []
    tol = rules.tax_tolerance()
    supplier_state = state_code(bill.supplier_gstin)
    buyer_state = state_code(buyer_gstin)
    inter_state = bool(supplier_state and buyer_state and supplier_state != buyer_state)

    sum_taxable = Decimal("0.00")
    for i, line in enumerate(bill.tax_lines, start=1):
        if line.rate_percent is None or line.taxable_value is None:
            issues.append(Issue("line_incomplete", f"line {i}: rate or taxable value unreadable", "tax_lines"))
            continue
        rate = Decimal(str(line.rate_percent)).normalize()
        taxable = _d(line.taxable_value)
        sum_taxable += taxable
        if (rate_issue := check_rate(rate, bill.invoice_date)):
            issues.append(rate_issue)
        tax = expected_tax(taxable, rate)
        cgst, sgst, igst = _d(line.cgst), _d(line.sgst), _d(line.igst)
        if inter_state:
            if not _close(igst, tax, tol) or cgst or sgst:
                issues.append(Issue("tax_mismatch",
                                    f"line {i}: inter-state, expected IGST {inr(tax)} on {inr(taxable)} at {rate}%, bill shows IGST {inr(igst)}, CGST {inr(cgst)}, SGST {inr(sgst)}",
                                    "tax_lines"))
        else:
            half = (tax / 2).quantize(PAISE, rounding=ROUND_HALF_UP)
            if igst and not (cgst or sgst):
                issues.append(Issue("tax_type_mismatch",
                                    f"line {i}: supplier and buyer in same state but bill charges IGST",
                                    "tax_lines"))
            elif not (_close(cgst, half, tol) and _close(sgst, half, tol)):
                issues.append(Issue("tax_mismatch",
                                    f"line {i}: expected CGST + SGST {inr(half)} each on {inr(taxable)} at {rate}%, bill shows {inr(cgst)} + {inr(sgst)}",
                                    "tax_lines"))

    taxable_total = money(bill.taxable_value)
    if bill.tax_lines and taxable_total is not None and not _close(sum_taxable, taxable_total, tol):
        issues.append(Issue("taxable_sum_mismatch",
                            f"lines add up to {inr(sum_taxable)}, bill says taxable {inr(taxable_total)}",
                            "taxable_value"))

    total = money(bill.total_amount)
    if taxable_total is not None and total is not None:
        computed = taxable_total + _d(bill.cgst) + _d(bill.sgst) + _d(bill.igst) + _d(bill.cess) + _d(bill.round_off)
        # Bills often round the grand total to the rupee without printing a round-off line.
        if not _close(computed, total, tol):
            issues.append(Issue("total_mismatch",
                                f"taxable + tax = {inr(computed)}, bill total is {inr(total)}",
                                "total_amount"))
    elif total is None:
        issues.append(Issue("total_missing", "grand total unreadable", "total_amount"))

    return issues


# ---------------------------------------------------------------- duplicates

def normalize_invoice_number(raw: Optional[str]) -> str:
    """'INV/2026-27/0042' and 'inv 2026 27 42' should collide; letters and digits only, leading zeros dropped per group."""
    if not raw:
        return ""
    groups = re.findall(r"[A-Za-z]+|\d+", raw.upper())
    return "".join(g.lstrip("0") or "0" if g.isdigit() else g for g in groups)


def dedupe_key(supplier_gstin: Optional[str], invoice_number: Optional[str], total_amount) -> Optional[str]:
    """Primary duplicate key: supplier GSTIN + invoice number + total. None if any part is missing."""
    gstin = normalize_gstin(supplier_gstin)
    inv = normalize_invoice_number(invoice_number)
    total = money(total_amount)
    if not (gstin and inv and total is not None):
        return None
    return f"{gstin}|{inv}|{total}"


def find_duplicate(key: Optional[str], existing_keys: Iterable[str]) -> bool:
    return key is not None and key in set(existing_keys)


def hamming(a: str, b: str) -> int:
    """Distance between two hex perceptual hashes of equal length."""
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def find_near_duplicate_image(phash: Optional[str], existing: Iterable[tuple[str, str]],
                              max_distance: Optional[int] = None) -> Optional[str]:
    """Secondary check: return the bill_id of a visually near-identical image, if any.

    `existing` is (bill_id, phash) pairs. Catches the same photo sent twice even when
    extraction differs between attempts; does not catch a re-photographed bill.
    """
    if not phash:
        return None
    limit = rules.image_hash_max_distance() if max_distance is None else max_distance
    for bill_id, other in existing:
        if other and len(other) == len(phash) and hamming(phash, other) <= limit:
            return bill_id
    return None


# ---------------------------------------------------------------- confidence & sanity

def low_confidence_fields(bill: BillExtraction) -> list[str]:
    threshold = rules.confidence_threshold()
    conf = bill.confidence.model_dump()
    return [f for f in rules.critical_fields() if f in conf and conf[f] < threshold]


def check_dates(bill: BillExtraction, today: Optional[date] = None) -> list[Issue]:
    today = today or date.today()
    if not bill.invoice_date:
        return [Issue("date_missing", "invoice date unreadable", "invoice_date")]
    try:
        d = date.fromisoformat(bill.invoice_date)
    except ValueError:
        return [Issue("date_invalid", f"invoice date '{bill.invoice_date}' is not a valid date", "invoice_date")]
    if d > today:
        return [Issue("date_future", f"invoice date {d} is in the future", "invoice_date")]
    return []


def validate_bill(bill: BillExtraction, buyer_gstin: Optional[str], today: Optional[date] = None) -> list[Issue]:
    """All non-duplicate checks. Duplicate checks need the store, so the pipeline runs them."""
    issues: list[Issue] = []
    if not bill.is_tax_invoice:
        issues.append(Issue("not_tax_invoice", "not a GST tax invoice (estimate/challan/cash memo): no ITC", None))

    ok, reason = validate_gstin(bill.supplier_gstin)
    if not ok:
        code = "gstin_missing" if reason == "missing" else "gstin_invalid"
        msg = "supplier GSTIN not found on bill: no ITC" if reason == "missing" else \
              f"supplier GSTIN {normalize_gstin(bill.supplier_gstin)} is invalid ({reason})"
        issues.append(Issue(code, msg, "supplier_gstin"))

    if not bill.invoice_number:
        issues.append(Issue("invoice_number_missing", "invoice number unreadable", "invoice_number"))

    issues.extend(check_dates(bill, today))
    issues.extend(check_tax_math(bill, buyer_gstin))

    for f in low_confidence_fields(bill):
        issues.append(Issue("low_confidence", f"not sure about {f.replace('_', ' ')}", f))
    return issues
