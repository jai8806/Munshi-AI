"""Flow 1: bill image -> extraction -> validation -> ledger or review queue -> reply text.

Plain Python, one step after another. The Lyzr agent layer wraps reconciliation later,
not this path.
"""
from __future__ import annotations

import io
import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Optional

from app.db import Store
from app.extract import ExtractionError, Extractor
from app.models import BillExtraction, Issue, ProcessResult, money
from app.validators import (
    dedupe_key,
    find_duplicate,
    find_near_duplicate_image,
    normalize_gstin,
    validate_bill,
)

log = logging.getLogger(__name__)


def image_phash(image: bytes) -> Optional[str]:
    try:
        import imagehash
        from PIL import Image
        return str(imagehash.phash(Image.open(io.BytesIO(image))))
    except Exception:  # PDFs and unreadable images just skip the secondary check
        return None


def inr(amount: Optional[Decimal]) -> str:
    """Rs 1,23,456.00 (Indian digit grouping)."""
    if amount is None:
        return "?"
    sign = "-" if amount < 0 else ""
    whole, frac = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}₹{whole}.{frac}"


def total_tax(b: BillExtraction) -> Decimal:
    return sum((money(x) or Decimal("0.00")) for x in (b.cgst, b.sgst, b.igst, b.cess))


def bill_row_fields(b: BillExtraction) -> dict:
    def s(v):
        m = money(v)
        return str(m) if m is not None else None
    try:
        inv_date = date.fromisoformat(b.invoice_date).isoformat() if b.invoice_date else None
    except ValueError:
        inv_date = None
    return {
        "supplier_name": b.supplier_name,
        "supplier_gstin": normalize_gstin(b.supplier_gstin),
        "invoice_number": b.invoice_number,
        "invoice_date": inv_date,
        "taxable_value": s(b.taxable_value),
        "cgst": s(b.cgst), "sgst": s(b.sgst), "igst": s(b.igst), "cess": s(b.cess),
        "total_amount": s(b.total_amount),
        "extraction": b.model_dump(),
    }


def format_reply(result: ProcessResult, duplicate_of_date: Optional[str] = None) -> str:
    b = result.extraction
    head = [
        f"🧾 {b.supplier_name or 'Unknown supplier'}"
        + (f" ({normalize_gstin(b.supplier_gstin)})" if b.supplier_gstin else ""),
        f"Invoice {b.invoice_number or '?'} · {b.invoice_date or 'date ?'}",
        f"Taxable {inr(money(b.taxable_value))} · GST {inr(total_tax(b))} · Total {inr(money(b.total_amount))}",
    ]
    if result.status == "posted":
        tail = ["✅ Posted to your purchase ledger."]
    elif result.status == "duplicate":
        tail = ["🔁 Duplicate: this bill is already recorded"
                + (f" (sent {duplicate_of_date[:10]})" if duplicate_of_date else "")
                + ". Not posted again."]
    elif result.status == "review":
        tail = ["⚠️ Sent to your accountant to check before posting:"]
        tail += [f"• {i.message}" for i in result.issues[:5]]
    else:
        tail = ["❌ Could not record this bill."]
    return "\n".join(head + [""] + tail)


def process_bill(image: bytes, mime_type: str, *, store: Store, extractor: Extractor,
                 buyer_gstin: Optional[str], wa_from: Optional[str] = None,
                 wa_message_id: Optional[str] = None, today: Optional[date] = None) -> ProcessResult:
    bill_id = store.insert_bill({"id": str(uuid.uuid4()), "status": "processing",
                                 "wa_from": wa_from, "wa_message_id": wa_message_id})
    phash = image_phash(image)
    image_path = store.save_image(bill_id, image, mime_type)
    store.update_bill(bill_id, {"image_path": image_path, "image_phash": phash})

    try:
        extraction = extractor(image, mime_type)
    except ExtractionError as e:
        log.exception("extraction failed for %s", bill_id)
        store.update_bill(bill_id, {"status": "rejected",
                                    "issues": [Issue("extraction_failed", str(e), severity="block").as_dict()]})
        store.audit("extraction_failed", bill_id, {"error": str(e)})
        empty = BillExtraction()
        return ProcessResult(bill_id, "rejected", empty, [],
                             "❌ Sorry, I couldn't read that bill. Please send a clearer, straight-on photo in good light.")

    issues = validate_bill(extraction, buyer_gstin, today)
    key = dedupe_key(extraction.supplier_gstin, extraction.invoice_number, extraction.total_amount)
    fields = {**bill_row_fields(extraction), "dedupe_key": key, "issues": [i.as_dict() for i in issues]}

    # Primary duplicate check: same supplier GSTIN + invoice number + total.
    if find_duplicate(key, store.dedupe_keys()):
        original_id = store.bill_id_for_key(key)
        original = store.get_bill(original_id) if original_id else None
        store.update_bill(bill_id, {**fields, "status": "duplicate", "duplicate_of": original_id})
        store.audit("duplicate_blocked", bill_id, {"duplicate_of": original_id, "dedupe_key": key})
        result = ProcessResult(bill_id, "duplicate", extraction, issues)
        result.reply_text = format_reply(result, original.get("created_at") if original else None)
        return result

    # Secondary: the same photo again, even if extraction came out different this time.
    near = find_near_duplicate_image(phash, [(i, h) for i, h in store.image_hashes() if i != bill_id])
    if near:
        issues.append(Issue("image_duplicate", "looks like the same photo as a bill already sent", None))
        fields["issues"] = [i.as_dict() for i in issues]

    if issues:
        store.update_bill(bill_id, {**fields, "status": "review"})
        store.add_to_review(bill_id, [i.as_dict() for i in issues])
        store.audit("sent_to_review", bill_id, {"issues": [i.code for i in issues]})
        result = ProcessResult(bill_id, "review", extraction, issues)
    else:
        store.update_bill(bill_id, {**fields, "status": "posted"})
        store.insert_ledger_entry({
            "bill_id": bill_id,
            "entry_date": fields["invoice_date"],
            "party_name": extraction.supplier_name,
            "party_gstin": fields["supplier_gstin"],
            "invoice_number": extraction.invoice_number,
            "taxable_value": fields["taxable_value"],
            "cgst": fields["cgst"] or "0.00", "sgst": fields["sgst"] or "0.00",
            "igst": fields["igst"] or "0.00", "cess": fields["cess"] or "0.00",
            "total_amount": fields["total_amount"],
            "itc_eligible": True,
        })
        store.audit("posted", bill_id, {"dedupe_key": key})
        result = ProcessResult(bill_id, "posted", extraction, [])

    result.reply_text = format_reply(result)
    return result
