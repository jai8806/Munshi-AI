"""Data shapes shared by extraction, validation and storage.

`BillExtraction` doubles as the Gemini response schema, so keep it to types
Gemini's structured output supports (str, float, bool, lists, nested objects).
Amounts arrive as floats from the model and are converted to Decimal by `money()`
before any arithmetic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

PAISE = Decimal("0.01")


def money(value) -> Optional[Decimal]:
    """Convert a model-provided number/string to Decimal rupees, rounded to paise."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = value.replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
    return Decimal(str(value)).quantize(PAISE, rounding=ROUND_HALF_UP)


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


class TaxLine(BaseModel):
    rate_percent: Optional[float] = Field(None, description="GST rate for this line, e.g. 5 or 18 (total rate, not the CGST half).")
    taxable_value: Optional[float] = Field(None, description="Taxable value of this line in rupees, before tax.")
    cgst: Optional[float] = None
    sgst: Optional[float] = None
    igst: Optional[float] = None


class FieldConfidence(BaseModel):
    """0.0-1.0: how sure the model is that it read each field correctly from the image."""
    supplier_name: float = 0.0
    supplier_gstin: float = 0.0
    invoice_number: float = 0.0
    invoice_date: float = 0.0
    taxable_value: float = 0.0
    total_amount: float = 0.0


class BillExtraction(BaseModel):
    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = Field(None, description="15-character GSTIN of the seller, exactly as printed. Null if absent.")
    buyer_gstin: Optional[str] = Field(None, description="GSTIN of the buyer if printed. Null if absent.")
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = Field(None, description="ISO format YYYY-MM-DD.")
    tax_lines: list[TaxLine] = Field(default_factory=list, description="One entry per GST rate on the bill.")
    taxable_value: Optional[float] = Field(None, description="Total taxable value before tax.")
    cgst: Optional[float] = None
    sgst: Optional[float] = None
    igst: Optional[float] = None
    cess: Optional[float] = None
    round_off: Optional[float] = None
    total_amount: Optional[float] = Field(None, description="Grand total payable as printed.")
    is_handwritten: bool = False
    is_tax_invoice: bool = Field(True, description="False for estimates, delivery challans or non-GST cash memos.")
    confidence: FieldConfidence = Field(default_factory=FieldConfidence)
    notes: Optional[str] = Field(None, description="Anything unreadable or ambiguous.")


Severity = Literal["review", "block"]


@dataclass
class Issue:
    code: str
    message: str
    field: Optional[str] = None
    severity: Severity = "review"

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "field": self.field, "severity": self.severity}


BillStatus = Literal["posted", "review", "duplicate", "rejected"]


@dataclass
class ProcessResult:
    bill_id: str
    status: BillStatus
    extraction: BillExtraction
    issues: list[Issue] = field(default_factory=list)
    reply_text: str = ""
