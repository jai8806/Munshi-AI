"""Accountant actions on the review queue.

Corrections go back through the same validators as WhatsApp bills. The accountant can
override validation issues (recorded in the audit log), but never a duplicate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from app.db import Store
from app.models import BillExtraction, FieldConfidence, Issue, TaxLine
from app.pipeline import bill_row_fields, ledger_row
from app.validators import dedupe_key, validate_bill, validate_gstin

EDITABLE = ("supplier_name", "supplier_gstin", "invoice_number", "invoice_date",
            "taxable_value", "cgst", "sgst", "igst", "cess", "total_amount")
AMOUNT_FIELDS = ("taxable_value", "cgst", "sgst", "igst", "cess")


@dataclass
class ReviewOutcome:
    ok: bool
    status: str
    issues: list[Issue] = field(default_factory=list)
    message: str = ""


def _corrected(bill: dict, edits: dict, rate_percent: Optional[float]) -> BillExtraction:
    data = dict(bill.get("extraction") or {})
    data.pop("source", None)
    changed = {k: v for k, v in edits.items() if k in EDITABLE and v not in (None, "")}
    for k, v in changed.items():
        data[k] = float(v) if k in AMOUNT_FIELDS + ("total_amount",) else str(v).strip()

    amounts_edited = any(k in AMOUNT_FIELDS for k in changed)
    if rate_percent is not None:
        # Accountant confirmed a single rate: check the whole bill as one line.
        data["tax_lines"] = [TaxLine(rate_percent=rate_percent, taxable_value=data.get("taxable_value"),
                                     cgst=data.get("cgst"), sgst=data.get("sgst"),
                                     igst=data.get("igst")).model_dump()]
    elif amounts_edited:
        # The model's per-rate lines no longer match the edited totals; check totals only.
        data["tax_lines"] = []

    bill_x = BillExtraction.model_validate(data)
    # A human has now looked at every field.
    bill_x.confidence = FieldConfidence(**{k: 1.0 for k in FieldConfidence.model_fields})
    return bill_x


def approve(store: Store, bill_id: str, *, actor: str, buyer_gstin: Optional[str],
            edits: Optional[dict] = None, rate_percent: Optional[float] = None,
            override: bool = False, note: str = "", today: Optional[date] = None) -> ReviewOutcome:
    bill = store.get_bill(bill_id)
    if not bill:
        return ReviewOutcome(False, "missing", message="bill not found")
    if bill.get("status") != "review":
        return ReviewOutcome(False, bill.get("status", "?"), message=f"bill is {bill.get('status')}, not in review")

    edits = edits or {}
    x = _corrected(bill, edits, rate_percent)
    issues = validate_bill(x, buyer_gstin, today)
    key = dedupe_key(x.supplier_gstin, x.invoice_number, x.total_amount)

    others = [i for i in store.bills_with_key(key) if i != bill_id] if key else []
    if others:
        return ReviewOutcome(False, "review", [Issue("duplicate", "same supplier, invoice no. and amount "
                                                     "as a bill already in the books", severity="block")],
                             "duplicate: cannot be posted, reject it instead")
    if issues and not override:
        return ReviewOutcome(False, "review", issues, "still has issues: fix them or approve with override")

    fields = bill_row_fields(x)
    missing = [k for k in ("invoice_date", "taxable_value", "total_amount") if not fields.get(k)]
    if missing:
        return ReviewOutcome(False, "review", [Issue("required", f"{', '.join(missing)} needed to post",
                                                     severity="block")], "required fields missing")

    itc_ok = validate_gstin(x.supplier_gstin)[0] and x.is_tax_invoice
    now = datetime.now(timezone.utc).isoformat()
    store.update_bill(bill_id, {**fields, "dedupe_key": key, "status": "posted",
                                "issues": [i.as_dict() for i in issues],
                                "reviewed_by": actor, "reviewed_at": now})
    store.insert_ledger_entry(ledger_row(bill_id, fields, itc_eligible=itc_ok))
    resolution = {"action": "approved", "edits": {k: v for k, v in edits.items() if v not in (None, "")},
                  "rate_percent": rate_percent, "overridden": [i.code for i in issues], "note": note,
                  "itc_eligible": itc_ok}
    store.resolve_review(bill_id, actor, resolution)
    store.audit("approved", bill_id, resolution, actor=actor)
    msg = "posted" + ("" if itc_ok else " (no ITC: GSTIN invalid or not a tax invoice)")
    return ReviewOutcome(True, "posted", issues, msg)


def reject(store: Store, bill_id: str, *, actor: str, reason: str) -> ReviewOutcome:
    bill = store.get_bill(bill_id)
    if not bill:
        return ReviewOutcome(False, "missing", message="bill not found")
    if bill.get("status") != "review":
        return ReviewOutcome(False, bill.get("status", "?"), message=f"bill is {bill.get('status')}, not in review")
    store.update_bill(bill_id, {"status": "rejected", "reviewed_by": actor,
                                "reviewed_at": datetime.now(timezone.utc).isoformat()})
    store.resolve_review(bill_id, actor, {"action": "rejected", "reason": reason})
    store.audit("rejected", bill_id, {"reason": reason}, actor=actor)
    return ReviewOutcome(True, "rejected", message="rejected")
