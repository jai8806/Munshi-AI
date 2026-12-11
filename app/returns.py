"""GSTR-3B draft, ITC set-off, late fee and interest. All Decimal, all rules from rules.json.

We PREPARE a draft for the owner or their CA. We never file.

Set-off order (Section 49, Rule 88A):
  1. IGST credit: against IGST, then CGST, then SGST.
  2. CGST credit: against CGST, then IGST. Never against SGST.
  3. SGST credit: against SGST, then IGST. Never against CGST.
  4. Cess credit: against cess only.
Late fee (Section 47, Notifications 76/2018 and 19/2021-CT): per day per Act, capped per Act by the
previous year's turnover; nil returns have a lower rate and cap.
Interest (Section 50(1)): 18% p.a. simple, on tax paid in cash after the due date.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Optional

from app import rules
from app.models import PAISE, inr
from app.reconcile import ReconResult, period_label

ZERO = Decimal("0.00")
HEADS = ("igst", "cgst", "sgst", "cess")
DEMO_SALES = Path(__file__).resolve().parents[1] / "fixtures" / "sales_demo.json"


def _q(x: Decimal) -> Decimal:
    return x.quantize(PAISE, rounding=ROUND_HALF_UP)


def _heads(d: Optional[dict] = None) -> dict:
    d = d or {}
    return {h: Decimal(str(d.get(h) or 0)).quantize(PAISE) for h in HEADS}


def _add(a: dict, b: dict) -> dict:
    return {h: a[h] + b[h] for h in HEADS}


def _total(d: dict) -> Decimal:
    return sum((d[h] for h in HEADS), ZERO)


# ---------------------------------------------------------------- due date

def due_date(period: str, filing: str = "monthly", qrmp_category: int = 1) -> date:
    """period is MMYYYY (tax period). Monthly 3B: 20th of the next month."""
    month, year = int(period[:2]), int(period[2:])
    nm, ny = (1, year + 1) if month == 12 else (month + 1, year)
    dd = rules.load_rules()["due_dates"]
    day = dd["GSTR-3B_monthly"] if filing == "monthly" else dd[f"GSTR-3B_qrmp_category_{qrmp_category}"]
    return date(ny, nm, day)


def days_late(due: date, filed_on: date) -> int:
    return max(0, (filed_on - due).days)


# ---------------------------------------------------------------- late fee & interest

@dataclass
class LateFee:
    days: int
    per_day_per_act: Decimal
    cap_per_act: Decimal
    per_act: Decimal
    total: Decimal
    acts: list[str]
    cap_label: str

    def to_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in self.__dict__.items()}


def late_fee(days: int, *, nil_return: bool, prev_fy_turnover: Decimal) -> LateFee:
    cfg = rules.load_rules()["late_fee_gstr3b"]
    acts = list(cfg["acts"])
    if nil_return:
        per_day, cap, label = Decimal(cfg["per_day_per_act_nil"]), Decimal(cfg["cap_per_act_nil"]), "nil return"
    else:
        per_day = Decimal(cfg["per_day_per_act"])
        band = next(b for b in cfg["caps_per_act_by_turnover"]
                    if b["turnover_upto"] is None or prev_fy_turnover <= Decimal(b["turnover_upto"]))
        cap, label = Decimal(band["cap"]), band["label"]
    per_act = min(per_day * max(days, 0), cap)
    return LateFee(days=max(days, 0), per_day_per_act=_q(per_day), cap_per_act=_q(cap),
                   per_act=_q(per_act), total=_q(per_act * len(acts)), acts=acts, cap_label=label)


def interest(cash_tax: Decimal, days: int) -> Decimal:
    cfg = rules.load_rules()["interest"]
    if days <= 0 or cash_tax <= 0:
        return ZERO
    return _q(cash_tax * Decimal(cfg["rate_percent_per_annum"]) * days
              / (Decimal(100) * Decimal(cfg["days_in_year"])))


# ---------------------------------------------------------------- set-off

@dataclass
class SetOff:
    liability: dict
    credit: dict
    used: list[tuple[str, str, Decimal]]   # (credit head, against head, amount)
    cash: dict
    carry_forward: dict

    @property
    def cash_total(self) -> Decimal:
        return _total(self.cash)


def set_off(liability: dict, credit: dict) -> SetOff:
    due = dict(liability)
    left = dict(credit)
    used: list[tuple[str, str, Decimal]] = []

    def apply(src: str, dst: str):
        amt = min(left[src], due[dst])
        if amt > 0:
            left[src] -= amt
            due[dst] -= amt
            used.append((src, dst, amt))

    for dst in ("igst", "cgst", "sgst"):   # Rule 88A: IGST credit first, fully
        apply("igst", dst)
    apply("cgst", "cgst"); apply("cgst", "igst")
    apply("sgst", "sgst"); apply("sgst", "igst")
    apply("cess", "cess")
    return SetOff(liability=dict(liability), credit=dict(credit), used=used, cash=due, carry_forward=left)


# ---------------------------------------------------------------- GSTR-3B draft

@dataclass
class Gstr3bDraft:
    gstin: str
    period: str
    due: date
    outward_taxable: Decimal
    outward_tax: dict
    exempt_nil_taxable: Decimal
    itc_claimable: dict          # per GSTR-2B, as claimable today
    itc_if_recovered: dict       # if every at-risk bill gets uploaded/corrected
    itc_at_risk: Decimal
    itc_not_in_books: Decimal
    setoff: SetOff
    setoff_if_recovered: SetOff
    prev_fy_turnover: Decimal
    simulated: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def nil_return(self) -> bool:
        return _total(self.outward_tax) == 0 and _total(self.itc_claimable) == 0

    def estimate(self, filed_on: date) -> dict:
        d = days_late(self.due, filed_on)
        fee = late_fee(d, nil_return=self.nil_return, prev_fy_turnover=self.prev_fy_turnover)
        intr = interest(self.setoff.cash_total, d)
        return {"filed_on": filed_on.isoformat(), "due": self.due.isoformat(), "days_late": d,
                "cash_tax": str(self.setoff.cash_total), "late_fee": fee.to_dict(),
                "interest": str(intr), "total_payable": str(self.setoff.cash_total + fee.total + intr)}

    def per_day_cost(self) -> dict:
        """What one more day of delay adds, before the late-fee cap bites."""
        fee = late_fee(1, nil_return=self.nil_return, prev_fy_turnover=self.prev_fy_turnover)
        return {"late_fee": fee.total, "interest": interest(self.setoff.cash_total, 1),
                "late_fee_cap": fee.cap_per_act * len(fee.acts)}

    def to_dict(self) -> dict:
        def s(d):
            return {k: str(v) for k, v in d.items()}
        return {
            "gstin": self.gstin, "period": self.period, "period_label": period_label(self.period),
            "due": self.due.isoformat(), "simulated": self.simulated, "nil_return": self.nil_return,
            "outward_taxable": str(self.outward_taxable), "outward_tax": s(self.outward_tax),
            "exempt_nil_taxable": str(self.exempt_nil_taxable),
            "itc_claimable": s(self.itc_claimable), "itc_if_recovered": s(self.itc_if_recovered),
            "itc_at_risk": str(self.itc_at_risk), "itc_not_in_books": str(self.itc_not_in_books),
            "setoff": {"used": [[a, b, str(c)] for a, b, c in self.setoff.used],
                       "cash": s(self.setoff.cash), "cash_total": str(self.setoff.cash_total),
                       "carry_forward": s(self.setoff.carry_forward)},
            "cash_total_if_recovered": str(self.setoff_if_recovered.cash_total),
            "prev_fy_turnover": str(self.prev_fy_turnover), "notes": self.notes,
        }


def load_sales(path: Path = DEMO_SALES) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_gstr3b(recon: ReconResult, sales: dict, gstin: str) -> Gstr3bDraft:
    outward = [_heads(r) for r in sales["outward"]]
    outward_tax = {h: sum((o[h] for o in outward), ZERO) for h in HEADS}
    outward_taxable = sum((Decimal(r["taxable_value"]) for r in sales["outward"]), ZERO)

    claimable = _heads()
    potential = _heads()
    for l in recon.lines:
        if l.status == "not_in_books":
            continue  # no bill in hand: can't claim (Section 16(2)(a))
        claimable = _add(claimable, _heads(l.claimable))
        potential = _add(potential, _heads(l.book_heads) if l.at_risk > 0 else _heads(l.claimable))

    notes = []
    if recon.itc_at_risk > 0:
        notes.append(f"{inr(recon.itc_at_risk)} ITC held back: not (fully) in GSTR-2B yet.")
    if recon.not_in_books_itc > 0:
        notes.append(f"{inr(recon.not_in_books_itc)} ITC in GSTR-2B has no bill in the books: get the bill to claim.")

    return Gstr3bDraft(
        gstin=gstin, period=recon.period, due=due_date(recon.period, sales["business"].get("filing", "monthly")),
        outward_taxable=_q(outward_taxable), outward_tax=outward_tax,
        exempt_nil_taxable=_q(Decimal(sales.get("exempt_nil_taxable", "0"))),
        itc_claimable=claimable, itc_if_recovered=potential,
        itc_at_risk=recon.itc_at_risk, itc_not_in_books=recon.not_in_books_itc,
        setoff=set_off(outward_tax, claimable), setoff_if_recovered=set_off(outward_tax, potential),
        prev_fy_turnover=Decimal(str(sales["business"]["prev_fy_turnover"])),
        simulated=recon.simulated or "SIMULATED" in sales.get("_note", ""), notes=notes,
    )


def gstr3b_json(d: Gstr3bDraft) -> dict:
    """Draft in the shape of the GSTR-3B offline JSON (tables 3.1 and 4). For CA review, not upload."""
    def amt(h: dict) -> dict:
        return {"iamt": float(h["igst"]), "camt": float(h["cgst"]), "samt": float(h["sgst"]), "csamt": float(h["cess"])}
    zero = {"iamt": 0, "camt": 0, "samt": 0, "csamt": 0}
    return {
        "_draft": "Prepared by Munshi AI for review. Not filed." + (" SIMULATED data." if d.simulated else ""),
        "gstin": d.gstin, "ret_period": d.period,
        "sup_details": {
            "osup_det": {"txval": float(d.outward_taxable), **amt(d.outward_tax)},
            "osup_zero": {"txval": 0, "iamt": 0, "csamt": 0},
            "osup_nil_exmp": {"txval": float(d.exempt_nil_taxable)},
            "isup_rev": {"txval": 0, **zero},
            "osup_nongst": {"txval": 0},
        },
        "itc_elg": {
            "itc_avl": [{"ty": "IMPG", **zero}, {"ty": "IMPS", **zero}, {"ty": "ISRC", **zero},
                        {"ty": "ISD", **zero}, {"ty": "OTH", **amt(d.itc_claimable)}],
            "itc_rev": [{"ty": "RUL", **zero}, {"ty": "OTH", **zero}],
            "itc_net": amt(d.itc_claimable),
            "itc_inelg": [{"ty": "RUL", **zero}, {"ty": "OTH", **zero}],
        },
    }


# ---------------------------------------------------------------- owner message

def owner_due_message(d: Gstr3bDraft, today: date) -> str:
    label = period_label(d.period)
    left = (d.due - today).days
    when = (f"due {d.due:%d %b %Y} ({left} day{'s' if left != 1 else ''} left)" if left >= 0
            else f"was due {d.due:%d %b %Y}: {-left} day{'s' if left != -1 else ''} late")
    out = [f"📅 GSTR-3B for {label} {when}.",
           f"Output GST {inr(_total(d.outward_tax))} − GST credit {inr(_total(d.itc_claimable))} "
           f"= {inr(d.setoff.cash_total)} to pay in cash."]
    if left < 0:
        e = d.estimate(today)
        out.append(f"⏰ If you file today: late fee {inr(Decimal(e['late_fee']['total']))} + interest "
                   f"{inr(Decimal(e['interest']))}. Total {inr(Decimal(e['total_payable']))}.")
    else:
        c = d.per_day_cost()
        out.append(f"⏰ Each day late adds {inr(c['late_fee'])} late fee (max {inr(c['late_fee_cap'])}) "
                   f"+ {inr(c['interest'])} interest.")
    saved = d.setoff.cash_total - d.setoff_if_recovered.cash_total
    if saved > 0:
        out.append(f"💡 If your suppliers upload the missing bills first, you pay {inr(saved)} less "
                   f"({inr(d.setoff_if_recovered.cash_total)}). Send NUDGE.")
    out.append("We prepare; you or your CA file.")
    if d.simulated:
        out.append("[SIMULATED sales and GSTR-2B for demo]")
    return "\n".join(out)
