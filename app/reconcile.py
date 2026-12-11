"""Flow 3: purchase ledger vs GSTR-2B -> ITC at risk, supplier-wise, with drafted nudges.

Why it matters: ITC can only be claimed for invoices that appear in the buyer's GSTR-2B
(Section 16(2)(aa), Rule 36(4)). A bill in the books that the supplier never uploaded, or
uploaded with a lower value, is credit the shop can lose.

Everything here is deterministic Decimal arithmetic. Message text is templated from the
computed numbers; an LLM may later polish wording but never touches figures.
"""
from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Literal, Optional

from app import rules
from app.models import money
from app.pipeline import inr
from app.validators import normalize_gstin, normalize_invoice_number

ZERO = Decimal("0.00")
DEFAULT_2B_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "gstr2b_mock.json"

Status = Literal["matched", "value_mismatch", "supplier_not_filed", "not_in_2b",
                 "itc_not_available", "not_in_books"]

AT_RISK_STATUSES = ("value_mismatch", "supplier_not_filed", "not_in_2b", "itc_not_available")


@dataclass
class Invoice:
    supplier_gstin: str
    supplier_name: str
    invoice_number: str
    invoice_date: Optional[date]
    taxable_value: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    cess: Decimal
    total_amount: Decimal
    itc_available: bool = True   # 2B 'itcavl'
    unavailable_reason: str = ""  # 2B 'rsn'

    @property
    def itc(self) -> Decimal:
        return self.cgst + self.sgst + self.igst + self.cess

    @property
    def heads(self) -> dict:
        return {"igst": self.igst, "cgst": self.cgst, "sgst": self.sgst, "cess": self.cess}

    @property
    def inv_key(self) -> str:
        return normalize_invoice_number(self.invoice_number)


@dataclass
class ReconLine:
    status: Status
    supplier_gstin: str
    supplier_name: str
    invoice_number: str
    invoice_date: Optional[str]
    book_taxable: Optional[Decimal]
    twob_taxable: Optional[Decimal]
    book_itc: Decimal
    twob_itc: Decimal
    at_risk: Decimal
    note: str = ""
    # Per tax head (igst/cgst/sgst/cess): what the bill shows, and what can be claimed now.
    book_heads: dict = field(default_factory=dict)
    claimable: dict = field(default_factory=dict)


@dataclass
class SupplierRisk:
    supplier_gstin: str
    supplier_name: str
    at_risk: Decimal
    lines: list[ReconLine] = field(default_factory=list)


@dataclass
class ReconResult:
    period: str                       # MMYYYY as in GSTR-2B rtnprd
    lines: list[ReconLine]
    book_itc: Decimal
    itc_at_risk: Decimal
    itc_safe: Decimal
    not_in_books_itc: Decimal
    by_supplier: list[SupplierRisk]
    simulated: bool = True

    def to_dict(self) -> dict:
        def conv(o):
            if isinstance(o, Decimal):
                return str(o)
            if isinstance(o, dict):
                return {k: conv(v) for k, v in o.items()}
            if isinstance(o, list):
                return [conv(v) for v in o]
            return o
        return conv(asdict(self))


# ---------------------------------------------------------------- loading

def _parse_date(s) -> Optional[date]:
    if not s:
        return None
    if isinstance(s, date):
        return s
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(s)[:10], fmt).date()
        except ValueError:
            continue
    return None


def _m(v) -> Decimal:
    x = money(v)
    return x if x is not None else ZERO


def _b2b_blocks(doc: dict) -> list[dict]:
    """The portal has shipped a few wrappers; accept the known ones."""
    data = doc.get("data", doc)
    for path in (("docdata", "b2b"), ("b2b",)):
        node = data
        for k in path:
            node = node.get(k) if isinstance(node, dict) else None
        if isinstance(node, list):
            return node
    return []


def load_gstr2b(source: Path | str | dict | None = None) -> tuple[str, str, list[Invoice]]:
    """Returns (buyer_gstin, period MMYYYY, invoices)."""
    if source is None or isinstance(source, (str, Path)):
        with open(source or DEFAULT_2B_PATH, encoding="utf-8") as f:
            doc = json.load(f)
    else:
        doc = source
    data = doc.get("data", doc)
    invoices = []
    for block in _b2b_blocks(doc):
        gstin = normalize_gstin(block.get("ctin")) or ""
        name = (block.get("trdnm") or "").strip()
        for inv in block.get("inv", []):
            invoices.append(Invoice(
                supplier_gstin=gstin, supplier_name=name,
                invoice_number=str(inv.get("inum", "")), invoice_date=_parse_date(inv.get("dt")),
                taxable_value=_m(inv.get("txval")), cgst=_m(inv.get("cgst")), sgst=_m(inv.get("sgst")),
                igst=_m(inv.get("igst")), cess=_m(inv.get("cess")), total_amount=_m(inv.get("val")),
                itc_available=str(inv.get("itcavl", "Y")).upper() != "N",
                unavailable_reason=inv.get("rsn", "") or "",
            ))
    return normalize_gstin(data.get("gstin")) or "", str(data.get("rtnprd", "")), invoices


def books_from_ledger(entries: Iterable[dict], period: Optional[str] = None) -> list[Invoice]:
    """Ledger rows (store or fixture) -> invoices. `period` MMYYYY filters by invoice month."""
    out = []
    for e in entries:
        if e.get("itc_eligible") is False:
            continue
        d = _parse_date(e.get("entry_date") or e.get("invoice_date"))
        if period and d and f"{d.month:02d}{d.year}" != period:
            continue
        out.append(Invoice(
            supplier_gstin=normalize_gstin(e.get("party_gstin") or e.get("supplier_gstin")) or "",
            supplier_name=e.get("party_name") or e.get("supplier_name") or "",
            invoice_number=str(e.get("invoice_number") or ""), invoice_date=d,
            taxable_value=_m(e.get("taxable_value")), cgst=_m(e.get("cgst")), sgst=_m(e.get("sgst")),
            igst=_m(e.get("igst")), cess=_m(e.get("cess")), total_amount=_m(e.get("total_amount")),
        ))
    return out


# ---------------------------------------------------------------- matching

def reconcile(books: list[Invoice], twob: list[Invoice], period: str) -> ReconResult:
    tol = rules.tax_tolerance()
    remaining = list(twob)
    filed_gstins = {i.supplier_gstin for i in twob}
    lines: list[ReconLine] = []

    def take(pred) -> Optional[Invoice]:
        for i, inv in enumerate(remaining):
            if pred(inv):
                return remaining.pop(i)
        return None

    for b in books:
        # 1) same supplier + same invoice number (after normalising separators/zeros)
        m = take(lambda t: t.supplier_gstin == b.supplier_gstin and t.inv_key == b.inv_key)
        note = ""
        # 2) same supplier + same date + same total: invoice number misread or retyped
        if m is None:
            m = take(lambda t: t.supplier_gstin == b.supplier_gstin and t.invoice_date == b.invoice_date
                     and abs(t.total_amount - b.total_amount) <= tol)
            if m is not None:
                note = f"matched on date and amount; 2B has invoice no. {m.invoice_number}"

        base = dict(supplier_gstin=b.supplier_gstin, supplier_name=b.supplier_name,
                    invoice_number=b.invoice_number,
                    invoice_date=b.invoice_date.isoformat() if b.invoice_date else None,
                    book_taxable=b.taxable_value, book_itc=b.itc, book_heads=b.heads)

        if m is None:
            if b.supplier_gstin in filed_gstins:
                lines.append(ReconLine("not_in_2b", twob_taxable=None, twob_itc=ZERO, at_risk=b.itc,
                                       note="supplier filed but left this invoice out", **base))
            else:
                lines.append(ReconLine("supplier_not_filed", twob_taxable=None, twob_itc=ZERO, at_risk=b.itc,
                                       note="supplier has not uploaded this period's invoices", **base))
            continue

        if not m.itc_available:
            lines.append(ReconLine("itc_not_available", twob_taxable=m.taxable_value, twob_itc=m.itc,
                                   at_risk=b.itc, note=m.unavailable_reason or "2B marks ITC not available", **base))
        elif b.itc - m.itc > tol:
            lines.append(ReconLine("value_mismatch", twob_taxable=m.taxable_value, twob_itc=m.itc,
                                   at_risk=b.itc - m.itc, claimable=m.heads,
                                   note=f"supplier uploaded taxable {m.taxable_value}, bill says {b.taxable_value}", **base))
        else:
            extra = "; 2B shows more tax than the bill: check the bill" if m.itc - b.itc > tol else ""
            lines.append(ReconLine("matched", twob_taxable=m.taxable_value, twob_itc=m.itc,
                                   at_risk=ZERO, claimable=b.heads, note=(note + extra).lstrip("; "), **base))

    for t in remaining:
        lines.append(ReconLine("not_in_books", supplier_gstin=t.supplier_gstin, supplier_name=t.supplier_name,
                               invoice_number=t.invoice_number,
                               invoice_date=t.invoice_date.isoformat() if t.invoice_date else None,
                               book_taxable=None, twob_taxable=t.taxable_value,
                               book_itc=ZERO, twob_itc=t.itc, at_risk=ZERO,
                               note="in 2B but no bill in the books"))

    book_itc = sum((l.book_itc for l in lines), ZERO)
    at_risk = sum((l.at_risk for l in lines), ZERO)
    not_in_books = sum((l.twob_itc for l in lines if l.status == "not_in_books"), ZERO)

    groups: "OrderedDict[str, SupplierRisk]" = OrderedDict()
    for l in lines:
        if l.status in AT_RISK_STATUSES:
            g = groups.setdefault(l.supplier_gstin, SupplierRisk(l.supplier_gstin, l.supplier_name, ZERO))
            g.at_risk += l.at_risk
            g.lines.append(l)
    by_supplier = sorted(groups.values(), key=lambda g: g.at_risk, reverse=True)

    return ReconResult(period=period, lines=lines, book_itc=book_itc, itc_at_risk=at_risk,
                       itc_safe=book_itc - at_risk, not_in_books_itc=not_in_books, by_supplier=by_supplier)


# ---------------------------------------------------------------- messages

def period_label(period: str) -> str:
    try:
        return date(int(period[2:]), int(period[:2]), 1).strftime("%b %Y")
    except (ValueError, IndexError):
        return period


def _reason_short(s: SupplierRisk) -> str:
    kinds = {l.status for l in s.lines}
    if kinds == {"supplier_not_filed"}:
        return "hasn't uploaded your bill" + ("s" if len(s.lines) > 1 else "")
    if kinds == {"value_mismatch"} and len(s.lines) == 1:
        l = s.lines[0]
        return f"uploaded {inr(l.twob_taxable)} instead of {inr(l.book_taxable)}"
    if kinds == {"not_in_2b"}:
        return f"left {len(s.lines)} bill{'s' if len(s.lines) > 1 else ''} out of their return"
    if kinds == {"itc_not_available"}:
        return "credit marked not available in 2B"
    return f"{len(s.lines)} problem bills"


def owner_summary(r: ReconResult) -> str:
    label = period_label(r.period)
    if r.itc_at_risk == ZERO:
        out = [f"✅ All {inr(r.book_itc)} GST credit for {label} matches your GSTR-2B."]
    else:
        out = [f"⚠️ {inr(r.itc_at_risk)} GST credit at risk for {label}"]
        for s in r.by_supplier:
            out.append(f"• {s.supplier_name}: {inr(s.at_risk)} ({_reason_short(s)})")
        out.append(f"✅ {inr(r.itc_safe)} matched and safe to claim.")
    nib = [l for l in r.lines if l.status == "not_in_books"]
    if nib:
        out.append("")
        out.append(f"💡 {len(nib)} bill{'s' if len(nib) > 1 else ''} in your 2B but not in your books "
                   f"({inr(r.not_in_books_itc)} credit): "
                   + ", ".join(f"{l.supplier_name.title()} {l.invoice_number}" for l in nib)
                   + ". Send me the bill to claim it.")
    if r.by_supplier:
        out.append("")
        out.append("Reply NUDGE for ready-to-send messages to these suppliers.")
    if r.simulated:
        out.append("")
        out.append("[SIMULATED GSTR-2B for demo]")
    return "\n".join(out)


def supplier_nudge(s: SupplierRisk, business_name: str, business_gstin: str, period: str) -> str:
    label = period_label(period)
    parts = [f"Namaste {s.supplier_name} ji,",
             f"This is {business_name} (GSTIN {business_gstin})."]
    for l in s.lines:
        d = date.fromisoformat(l.invoice_date).strftime("%d-%m-%Y") if l.invoice_date else ""
        if l.status in ("supplier_not_filed", "not_in_2b"):
            parts.append(f"Your invoice {l.invoice_number} dated {d} (GST {inr(l.book_itc)}) does not appear "
                         f"in our GSTR-2B for {label}. Please upload it in your GSTR-1/IFF.")
        elif l.status == "value_mismatch":
            parts.append(f"Your invoice {l.invoice_number} dated {d} shows taxable value {inr(l.twob_taxable)} "
                         f"in our GSTR-2B, but the bill is for {inr(l.book_taxable)}. "
                         f"Please correct it by amendment in your next GSTR-1.")
        elif l.status == "itc_not_available":
            parts.append(f"Your invoice {l.invoice_number} dated {d} shows ITC not available in our GSTR-2B "
                         f"({l.note}). Please check how it was reported.")
    parts.append(f"This blocks {inr(s.at_risk)} of our GST credit. Thank you 🙏")
    return "\n".join(parts)


def all_nudges(r: ReconResult, business_name: str, business_gstin: str) -> list[tuple[SupplierRisk, str]]:
    return [(s, supplier_nudge(s, business_name, business_gstin, r.period)) for s in r.by_supplier]
