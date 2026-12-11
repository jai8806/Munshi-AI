"""Demo plumbing: seed the SIMULATED ledger and run reconciliation against the configured 2B."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Optional

from app.config import get_settings
from app.db import Store
from app.reconcile import ReconResult, books_from_ledger, load_gstr2b, reconcile
from app.returns import DEMO_SALES, Gstr3bDraft, build_gstr3b, load_sales
from app.validators import dedupe_key

DEMO_LEDGER = Path(__file__).resolve().parents[1] / "fixtures" / "ledger_demo.json"


def seed_demo_ledger(store: Store, path: Path = DEMO_LEDGER) -> int:
    """Insert fixture bills as posted bills + ledger rows. Skips any already present (by dedupe key).

    Seeded bills take part in duplicate detection, so re-sending one of them on WhatsApp
    during the demo is caught as a duplicate.
    """
    with open(path, encoding="utf-8") as f:
        entries = json.load(f)["entries"]
    existing = set(store.dedupe_keys())
    added = 0
    for e in entries:
        key = dedupe_key(e["supplier_gstin"], e["invoice_number"], e["total_amount"])
        if key in existing:
            continue
        bill_id = store.insert_bill({
            "id": str(uuid.uuid4()), "status": "posted", "wa_from": "fixture",
            "supplier_name": e["supplier_name"], "supplier_gstin": e["supplier_gstin"],
            "invoice_number": e["invoice_number"], "invoice_date": e["invoice_date"],
            "taxable_value": e["taxable_value"], "cgst": e["cgst"], "sgst": e["sgst"],
            "igst": e["igst"], "cess": e["cess"], "total_amount": e["total_amount"],
            "dedupe_key": key, "issues": [], "extraction": {"source": "SIMULATED fixture"},
        })
        store.insert_ledger_entry({
            "bill_id": bill_id, "entry_date": e["invoice_date"], "party_name": e["supplier_name"],
            "party_gstin": e["supplier_gstin"], "invoice_number": e["invoice_number"],
            "taxable_value": e["taxable_value"], "cgst": e["cgst"], "sgst": e["sgst"],
            "igst": e["igst"], "cess": e["cess"], "total_amount": e["total_amount"], "itc_eligible": True,
        })
        existing.add(key)
        added += 1
    if added:
        store.audit("demo_seeded", None, {"entries": added}, actor="system")
    return added


def run_reconciliation(store: Store, gstr2b_source: Optional[str] = None) -> ReconResult:
    s = get_settings()
    source = gstr2b_source or s.gstr2b_path or None
    _, period, twob = load_gstr2b(source)
    books = books_from_ledger(store.ledger_entries(), period)
    result = reconcile(books, twob, period)
    # Only a real 2B downloaded from the portal is not simulated.
    result.simulated = not (source and "mock" not in str(source))
    return result


def build_draft(store: Store) -> Gstr3bDraft:
    s = get_settings()
    sales = load_sales(Path(s.sales_path) if s.sales_path else DEMO_SALES)
    gstin = s.business_gstin or sales["business"]["gstin"]
    return build_gstr3b(run_reconciliation(store), sales, gstin)
