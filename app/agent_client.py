"""Reconciliation agent: answers the owner's free-form questions about GST credit and returns.

Chain: Lyzr Agent Studio -> direct Gemini -> code-built summary. Every step gets the same FACTS
(computed in Python) and must not invent numbers: `amounts_are_grounded` rejects any reply
containing a rupee amount that isn't in FACTS, and the chain moves on.

Lyzr API per their official client (lyzr-adk 0.1.12, lyzr/inference.py):
  POST https://agent-prod.studio.lyzr.ai/v3/inference/chat/
  headers: x-api-key     body: {agent_id, session_id, message, user_id}     reply: {"response": ...}
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

import httpx

from app.config import get_settings
from app.models import inr
from app.reconcile import ReconResult, owner_summary, period_label
from app.returns import Gstr3bDraft

log = logging.getLogger(__name__)

LYZR_CHAT_URL = "https://agent-prod.studio.lyzr.ai/v3/inference/chat/"
SYSTEM_PROMPT = (Path(__file__).resolve().parents[1] / "lyzr" / "reconciliation_agent.md").read_text(encoding="utf-8")


@dataclass
class AgentAnswer:
    text: str
    source: str                      # "lyzr" | "gemini" | "template"
    rejected: list[str] = field(default_factory=list)   # why earlier steps were skipped


# ---------------------------------------------------------------- facts

def build_facts(recon: ReconResult, draft: Gstr3bDraft, business_name: str, today: date) -> dict:
    per_day = draft.per_day_cost()
    return {
        "business": business_name,
        "today": today.isoformat(),
        "simulated": recon.simulated or draft.simulated,
        "period": period_label(recon.period),
        "itc": {
            "in_books": inr(recon.book_itc),
            "at_risk": inr(recon.itc_at_risk),
            "safe_to_claim": inr(recon.itc_safe),
            "in_2b_but_bill_missing": inr(recon.not_in_books_itc),
        },
        "suppliers_at_risk": [
            {"name": s.supplier_name, "gstin": s.supplier_gstin, "at_risk": inr(s.at_risk),
             "bills": [{"invoice": l.invoice_number, "date": l.invoice_date, "problem": l.status.replace("_", " "),
                        "bill_taxable": inr(l.book_taxable), "taxable_in_2b": inr(l.twob_taxable) if l.twob_taxable is not None else None,
                        "gst_at_risk": inr(l.at_risk)} for l in s.lines]}
            for s in recon.by_supplier
        ],
        "bills_in_2b_not_in_books": [
            {"supplier": l.supplier_name, "invoice": l.invoice_number, "gst": inr(l.twob_itc)}
            for l in recon.lines if l.status == "not_in_books"
        ],
        "gstr3b": {
            "due": draft.due.isoformat(),
            "days_left": (draft.due - today).days,
            "output_gst": inr(sum(draft.outward_tax.values(), Decimal("0"))),
            "gst_credit_used": inr(sum(draft.itc_claimable.values(), Decimal("0"))),
            "cash_to_pay": inr(draft.setoff.cash_total),
            "cash_if_suppliers_upload": inr(draft.setoff_if_recovered.cash_total),
            "saving_if_suppliers_upload": inr(draft.setoff.cash_total - draft.setoff_if_recovered.cash_total),
            "late_fee_per_day": inr(per_day["late_fee"]),
            "late_fee_max": inr(per_day["late_fee_cap"]),
            "interest_per_day": inr(per_day["interest"]),
        },
    }


def build_message(question: str, facts: dict) -> str:
    return (f"FACTS (computed by Munshi's code; the only numbers you may use):\n"
            f"{json.dumps(facts, ensure_ascii=False, indent=1)}\n\n"
            f"OWNER'S QUESTION:\n{question.strip()}")


# ---------------------------------------------------------------- number guard

AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr|rupees?)\s*([0-9][0-9,]*(?:\.[0-9]+)?)|([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.[0-9]+)?|[0-9]+\.[0-9]{2})",
                       re.IGNORECASE)


def _num(s: str) -> Optional[Decimal]:
    try:
        return Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None


def _fact_numbers(obj) -> set[Decimal]:
    out: set[Decimal] = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out |= _fact_numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _fact_numbers(v)
    elif isinstance(obj, str):
        for m in AMOUNT_RE.finditer(obj):
            n = _num(m.group(1) or m.group(2))
            if n is not None:
                out.add(n)
    return out


def amounts_are_grounded(reply: str, facts: dict) -> tuple[bool, list[str]]:
    """Every rupee-looking amount in the reply must equal one in FACTS (Rs 4,320 == ₹4,320.00)."""
    allowed = _fact_numbers(facts)
    bad = []
    for m in AMOUNT_RE.finditer(reply):
        raw = m.group(1) or m.group(2)
        n = _num(raw)
        if n is None or n not in allowed:
            bad.append(raw)
    return (not bad, bad)


# ---------------------------------------------------------------- backends

class AgentError(Exception):
    pass


def ask_lyzr(message: str, session_id: str, user_id: str) -> str:
    s = get_settings()
    if not (s.lyzr_api_key and s.lyzr_agent_id):
        raise AgentError("LYZR_API_KEY / LYZR_AGENT_ID not set")
    try:
        r = httpx.post(LYZR_CHAT_URL, headers={"x-api-key": s.lyzr_api_key, "Content-Type": "application/json"},
                       json={"agent_id": s.lyzr_agent_id, "session_id": session_id,
                             "message": message, "user_id": user_id}, timeout=45)
    except httpx.HTTPError as e:
        raise AgentError(f"Lyzr request failed: {e}") from e
    if r.status_code >= 400:
        raise AgentError(f"Lyzr {r.status_code}: {r.text[:300]}")
    text = (r.json().get("response") or "").strip()
    if not text:
        raise AgentError("Lyzr returned an empty response")
    return text


def ask_gemini(message: str) -> str:
    s = get_settings()
    if not s.gemini_api_key:
        raise AgentError("GEMINI_API_KEY not set")
    from google import genai
    from google.genai import types
    try:
        resp = genai.Client(api_key=s.gemini_api_key).models.generate_content(
            model=s.gemini_model, contents=message,
            config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT, temperature=0.2))
    except Exception as e:  # noqa: BLE001
        raise AgentError(f"Gemini failed: {e}") from e
    if not (resp.text or "").strip():
        raise AgentError("Gemini returned no text")
    return resp.text.strip()


# ---------------------------------------------------------------- chain

def answer_question(question: str, *, recon: ReconResult, draft: Gstr3bDraft, owner_id: str,
                    today: Optional[date] = None) -> AgentAnswer:
    s = get_settings()
    facts = build_facts(recon, draft, s.business_name or "the shop", today or date.today())
    message = build_message(question, facts)
    rejected: list[str] = []

    for name, call in (("lyzr", lambda: ask_lyzr(message, session_id=f"wa-{owner_id}", user_id=owner_id)),
                       ("gemini", lambda: ask_gemini(message))):
        try:
            reply = call()
        except AgentError as e:
            rejected.append(f"{name}: {e}")
            continue
        ok, bad = amounts_are_grounded(reply, facts)
        if ok:
            if facts["simulated"] and "SIMULATED" not in reply:
                reply += "\n[SIMULATED data for demo]"
            return AgentAnswer(reply, name, rejected)
        rejected.append(f"{name}: invented amounts {bad}")
        log.warning("%s reply rejected, amounts not in facts: %s", name, bad)

    return AgentAnswer(owner_summary(recon), "template", rejected)
