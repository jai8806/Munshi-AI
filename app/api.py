"""JSON API for the accountant dashboard (and later the Lyzr agent's tools).

Protected by API_TOKEN (header X-API-Key) when set. Leave it empty only on localhost.
"""
from __future__ import annotations

import logging
import mimetypes
from collections import Counter
from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app import review, whatsapp
from app.config import get_settings
from app.db import get_store
from app.demo import build_draft, run_reconciliation
from app.pipeline import inr
from app.reconcile import all_nudges, owner_summary
from app.returns import gstr3b_json, late_fee

log = logging.getLogger(__name__)


def require_token(x_api_key: Optional[str] = Header(default=None)):
    token = get_settings().api_token
    if token and x_api_key != token:
        raise HTTPException(status_code=401, detail="bad or missing X-API-Key")


router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])


def _notify_owner(bill: dict, text: str, background: BackgroundTasks) -> None:
    to = (bill or {}).get("wa_from") or ""
    if to.isdigit():  # skip fixtures and local test runs
        background.add_task(_safe_send, to, text)


def _safe_send(to: str, text: str) -> None:
    try:
        whatsapp.send_text(to, text)
    except Exception:
        log.exception("owner notification failed")


@router.get("/summary")
def summary():
    store = get_store()
    counts = Counter(b.get("status") for b in store.list_bills())
    ledger = store.ledger_entries()
    itc = sum((Decimal(str(e.get(k) or 0)) for e in ledger if e.get("itc_eligible", True)
               for k in ("cgst", "sgst", "igst", "cess")), Decimal("0"))
    r = run_reconciliation(store)
    return {"bills": dict(counts), "open_reviews": len(store.open_review_items()),
            "ledger_entries": len(ledger), "book_itc": str(itc),
            "itc_at_risk": str(r.itc_at_risk), "period": r.period, "simulated": r.simulated}


@router.get("/review")
def review_queue():
    store = get_store()
    out = []
    for item in store.open_review_items():
        bill = store.get_bill(item["bill_id"]) or {}
        out.append({**item, "bill": bill})
    return out


class ApproveBody(BaseModel):
    actor: str = "accountant"
    edits: dict = {}
    rate_percent: Optional[float] = None
    override: bool = False
    note: str = ""


class RejectBody(BaseModel):
    actor: str = "accountant"
    reason: str


@router.post("/review/{bill_id}/approve")
def approve(bill_id: str, body: ApproveBody, background: BackgroundTasks):
    store = get_store()
    out = review.approve(store, bill_id, actor=body.actor, buyer_gstin=get_settings().business_gstin,
                         edits=body.edits, rate_percent=body.rate_percent,
                         override=body.override, note=body.note)
    if out.ok:
        bill = store.get_bill(bill_id)
        _notify_owner(bill, f"✅ Your accountant checked the {bill.get('supplier_name') or ''} bill "
                            f"{bill.get('invoice_number') or ''} ({inr(Decimal(bill['total_amount']))}) "
                            f"and posted it to your ledger.", background)
    return {"ok": out.ok, "status": out.status, "message": out.message,
            "issues": [i.as_dict() for i in out.issues]}


@router.post("/review/{bill_id}/reject")
def reject(bill_id: str, body: RejectBody, background: BackgroundTasks):
    store = get_store()
    out = review.reject(store, bill_id, actor=body.actor, reason=body.reason)
    if out.ok:
        bill = store.get_bill(bill_id)
        _notify_owner(bill, f"❌ Your accountant did not post the {bill.get('supplier_name') or ''} bill "
                            f"{bill.get('invoice_number') or ''}: {body.reason}", background)
    return {"ok": out.ok, "status": out.status, "message": out.message}


@router.get("/bills")
def bills(status: Optional[str] = None):
    return get_store().list_bills(status)


@router.get("/bills/{bill_id}/image")
def bill_image(bill_id: str):
    store = get_store()
    bill = store.get_bill(bill_id)
    if not bill or not bill.get("image_path"):
        raise HTTPException(status_code=404, detail="no image")
    data = store.get_image(bill["image_path"])
    mime = mimetypes.guess_type(bill["image_path"])[0] or "image/jpeg"
    if data[:4] == b"\x89PNG":
        mime = "image/png"
    elif data[:4] == b"%PDF":
        mime = "application/pdf"
    return Response(content=data, media_type=mime)


@router.get("/ledger")
def ledger():
    return get_store().ledger_entries()


@router.get("/audit")
def audit(limit: int = 200):
    return get_store().audit_entries(limit)


@router.get("/whatsapp/status")
def whatsapp_status():
    """Debug WhatsApp without reading host logs: does the token work, and what happened recently."""
    return {"token_check": whatsapp.check_token(), "events": list(whatsapp.EVENTS)}


@router.get("/reconcile")
def reconcile_api():
    """ITC at risk, supplier-wise. Used by the dashboard and as a Lyzr agent tool."""
    s = get_settings()
    r = run_reconciliation(get_store())
    return {**r.to_dict(), "owner_summary": owner_summary(r),
            "nudges": [{"supplier_gstin": sr.supplier_gstin, "supplier_name": sr.supplier_name,
                        "at_risk": str(sr.at_risk), "message": text}
                       for sr, text in all_nudges(r, s.business_name, s.business_gstin)]}


@router.post("/demo/reset")
def demo_reset():
    """Wipe all data and reseed the demo ledger. Only when DEMO_SEED=1 (never on a real shop's data)."""
    if not get_settings().demo_seed:
        raise HTTPException(status_code=403, detail="demo reset is only allowed with DEMO_SEED=1")
    from app.demo import seed_demo_ledger
    store = get_store()
    store.reset()
    from app import main
    main._seen.clear()
    return {"ok": True, "seeded": seed_demo_ledger(store)}


@router.get("/gstr3b")
def gstr3b(filed_on: Optional[date] = None):
    """Draft GSTR-3B for the reconciled period, plus cost of filing on `filed_on` (default: due date)."""
    d = build_draft(get_store())
    return {**d.to_dict(), "estimate": d.estimate(filed_on or d.due),
            "per_day": {k: str(v) for k, v in d.per_day_cost().items()}}


@router.get("/gstr3b/json")
def gstr3b_export():
    return gstr3b_json(build_draft(get_store()))


@router.get("/late-fee")
def late_fee_calc(days_late: int, prev_fy_turnover: Decimal, nil_return: bool = False,
                  cash_tax: Decimal = Decimal("0")):
    """Stand-alone calculator: late fee and interest for any return."""
    from app.returns import interest
    fee = late_fee(days_late, nil_return=nil_return, prev_fy_turnover=prev_fy_turnover)
    intr = interest(cash_tax, days_late)
    return {"late_fee": fee.to_dict(), "interest": str(intr), "total": str(fee.total + intr)}


class AskBody(BaseModel):
    question: str
    owner_id: str = "dashboard"


@router.post("/agent/ask")
def agent_ask(body: AskBody):
    """The reconciliation agent's answer, which backend gave it, and why earlier backends were skipped."""
    from app.agent_client import answer_question
    store = get_store()
    ans = answer_question(body.question, recon=run_reconciliation(store), draft=build_draft(store),
                          owner_id=body.owner_id)
    return {"answer": ans.text, "source": ans.source, "skipped": ans.rejected}
