"""Run a folder of bill photos through Flow 1 and compare with the folder's expected.json.

Used by scripts/check_bills.py (real Gemini) and tests/test_bill_fixtures.py (offline).
A fresh MemoryStore per folder, optionally seeded with the demo ledger, so nothing touches Supabase.

expected.json:
  {"seed_demo_ledger": true,
   "bills": {"01_x.jpg": {"status": "posted|review|duplicate|rejected",
                          "issues": ["gstin_invalid", ...],        # each must be raised (others allowed)
                          "fields": {"supplier_gstin": ..., "invoice_number": ..., "total_amount": ...}}}}
Files without an entry are still run and reported, just not judged.
"""
from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from app.db import MemoryStore
from app.extract import Extractor
from app.models import money
from app.pipeline import process_bill
from app.validators import normalize_gstin, normalize_invoice_number

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".pdf"}
# Fields a misread would hurt: compared exactly (after normalising) when expected.json gives them.
KEY_FIELDS = ("supplier_gstin", "invoice_number", "invoice_date", "taxable_value", "total_amount")


@dataclass
class BillOutcome:
    file: str
    status: str
    issues: list[str]
    extracted: dict
    expected: Optional[dict] = None
    problems: list[str] = field(default_factory=list)

    @property
    def judged(self) -> bool:
        return self.expected is not None

    @property
    def ok(self) -> bool:
        return not self.problems


def _norm(name: str, v):
    if v is None:
        return None
    if name == "supplier_gstin":
        return normalize_gstin(str(v))
    if name == "invoice_number":
        return normalize_invoice_number(str(v))
    if name in ("taxable_value", "total_amount"):
        return money(v)
    return str(v)


def compare(expected: dict, status: str, issues: list[str], extracted: dict) -> list[str]:
    problems = []
    if expected.get("status") and expected["status"] != status:
        problems.append(f"status {status}, expected {expected['status']}")
    missing = [c for c in expected.get("issues", []) if c not in issues]
    if missing:
        problems.append(f"expected issue(s) not raised: {', '.join(missing)}")
    for name in KEY_FIELDS:
        want = (expected.get("fields") or {}).get(name)
        if want is None:
            continue
        got = extracted.get(name)
        if _norm(name, got) != _norm(name, want):
            problems.append(f"{name} read as {got!r}, bill says {want!r}")
    return problems


def bill_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXT)


def load_expected(folder: Path) -> dict:
    f = folder / "expected.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"bills": {}}


def run_folder(folder: Path, extractor: Extractor, buyer_gstin: Optional[str],
               today: Optional[date] = None) -> list[BillOutcome]:
    spec = load_expected(folder)
    store = MemoryStore()
    if spec.get("seed_demo_ledger"):
        from app.demo import seed_demo_ledger
        seed_demo_ledger(store)
    out = []
    for p in bill_files(folder):
        mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
        r = process_bill(p.read_bytes(), mime, store=store, extractor=extractor,
                         buyer_gstin=buyer_gstin, wa_from="billcheck", today=today)
        codes = [i.code for i in r.issues]
        extracted = r.extraction.model_dump()
        exp = spec.get("bills", {}).get(p.name)
        o = BillOutcome(p.name, r.status, codes, extracted, exp)
        if exp is not None:
            o.problems = compare(exp, r.status, codes, extracted)
        out.append(o)
    return out


def total(v) -> str:
    m = money(v)
    return f"{m:,.2f}" if m is not None else "?"


def report(outcomes: list[BillOutcome]) -> str:
    lines = []
    for o in outcomes:
        mark = "    " if not o.judged else ("PASS" if o.ok else "FAIL")
        lines.append(f"{mark}  {o.file}: {o.status.upper()}  total {total(o.extracted.get('total_amount'))}"
                     + (f"  issues: {', '.join(o.issues)}" if o.issues else ""))
        lines += [f"        - {p}" for p in o.problems]
    judged = [o for o in outcomes if o.judged]
    failed = [o for o in judged if not o.ok]
    lines.append(f"\n{len(judged) - len(failed)}/{len(judged)} judged bills as expected"
                 + (f"; {len(outcomes) - len(judged)} not in expected.json" if len(outcomes) > len(judged) else ""))
    return "\n".join(lines)


