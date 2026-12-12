"""Draw the SIMULATED demo bill photos and their expected outcomes.

    python scripts/make_demo_bills.py

Writes fixtures/bills/demo/*.png and fixtures/bills/demo/expected.json. One spec here drives both,
so the picture and the expected numbers cannot drift apart. Amounts are computed with Decimal.

The four bills cover the demo's Flow 1 cases:
  01 clean bill            -> posted
  02 wrong supplier GSTIN  -> review (checksum)
  03 re-print of a seeded demo bill (Sri Lakshmi SLT/26-27/0042) -> duplicate
  04 grand total that does not add up -> review

New bills are dated December 2026 so posting them does not change the November
reconciliation (ITC at risk stays Rs 4,320 during the demo).
"""
from __future__ import annotations

import json
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.validators import gstin_check_char  # noqa: E402

OUT = ROOT / "fixtures" / "bills" / "demo"
BUYER = ("Sharma Kirana & General Stores", "29ABRPS4821K1ZW", "14, 4th Cross, Malleshwaram, Bengaluru 560003")
P = Decimal("0.01")


def gstin(state: str, pan: str) -> str:
    body = f"{state}{pan}1Z"
    return body + gstin_check_char(body)


def corrupt(g: str) -> str:
    """Same GSTIN with the checksum character wrong: a typical misprint."""
    last = "7" if g[-1] != "7" else "8"
    return g[:-1] + last


MYSORE = gstin("29", "AAMFM4417K")
NANDI = gstin("29", "AAGFN6620P")
CHAMUNDI = gstin("29", "AACFC1938H")

# items: (description, HSN, qty, unit price, GST rate %)
BILLS = [
    {
        "file": "01_clean.png", "expect": "posted", "issues": [],
        "supplier": ("Mysore Provision Stores", MYSORE, "88, Sayyaji Rao Road, Mysuru 570001"),
        "invoice_number": "MPS/26-27/1187", "invoice_date": "2026-12-04",
        "items": [("Toor dal 1 kg", "0713", 40, "105.00", 5), ("Basmati rice 5 kg", "1006", 10, "380.00", 5),
                  ("Detergent powder 1 kg", "3402", 30, "140.00", 18)],
    },
    {
        "file": "02_wrong_gstin.png", "expect": "review", "issues": ["gstin_invalid"],
        "supplier": ("Nandi Agencies", corrupt(NANDI), "21, Old Madras Road, Bengaluru 560016"),
        "invoice_number": "NA/2026/0954", "invoice_date": "2026-12-05",
        "items": [("Sunflower oil 1 L", "1512", 40, "150.00", 5)],
    },
    {
        "file": "03_duplicate_sri_lakshmi.png", "expect": "duplicate", "issues": [],
        "supplier": ("Sri Lakshmi Traders", "29AAKFS7310M1ZO", "5, Avenue Road, Bengaluru 560002"),
        "invoice_number": "SLT/26-27/0042", "invoice_date": "2026-11-03",
        "items": [("Shampoo sachets (box of 100)", "3305", 25, "400.00", 18)],
        "rotate": 2.5,
    },
    {
        "file": "04_total_wrong.png", "expect": "review", "issues": ["total_mismatch"],
        "supplier": ("Chamundi Dairy Products", CHAMUNDI, "3, KRS Road, Mysuru 570016"),
        "invoice_number": "CDP-7731", "invoice_date": "2026-12-06",
        "items": [("Ghee 500 ml", "0405", 10, "300.00", 5)],
        "printed_total_delta": "100.00",
    },
]


def compute(b: dict) -> dict:
    lines: dict[int, Decimal] = {}
    for _, _, qty, price, rate in b["items"]:
        lines[rate] = lines.get(rate, Decimal("0")) + Decimal(qty) * Decimal(price)
    tax_lines, cgst, sgst = [], Decimal("0.00"), Decimal("0.00")
    for rate, taxable in sorted(lines.items()):
        tax = (taxable * rate / 100).quantize(P, ROUND_HALF_UP)
        half = (tax / 2).quantize(P, ROUND_HALF_UP)
        tax_lines.append({"rate_percent": rate, "taxable_value": str(taxable.quantize(P)),
                          "cgst": str(half), "sgst": str(half)})
        cgst += half
        sgst += half
    taxable = sum(lines.values(), Decimal("0")).quantize(P)
    total = taxable + cgst + sgst + Decimal(b.get("printed_total_delta", "0"))
    return {"supplier_name": b["supplier"][0], "supplier_gstin": b["supplier"][1],
            "buyer_gstin": BUYER[1], "invoice_number": b["invoice_number"],
            "invoice_date": b["invoice_date"], "tax_lines": tax_lines,
            "taxable_value": str(taxable), "cgst": str(cgst), "sgst": str(sgst), "igst": "0.00",
            "total_amount": str(total)}


def font(size: int, bold: bool = False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for d in ("/usr/share/fonts/truetype/dejavu", "/Library/Fonts", "C:/Windows/Fonts"):
        try:
            return ImageFont.truetype(f"{d}/{name}", size)
        except OSError:
            continue
    return ImageFont.load_default()


def draw(b: dict, f: dict) -> Image.Image:
    W, H = 1000, 1300
    img = Image.new("RGB", (W, H), (252, 250, 244))
    d = ImageDraw.Draw(img)
    big, bold, reg, small = font(34, True), font(22, True), font(20), font(16)
    name, sg, addr = b["supplier"]
    d.text((W // 2, 50), name, font=big, fill="black", anchor="mm")
    d.text((W // 2, 90), addr, font=reg, fill="black", anchor="mm")
    d.text((W // 2, 120), f"GSTIN: {sg}", font=bold, fill="black", anchor="mm")
    d.line((40, 150, W - 40, 150), fill="black", width=2)
    d.text((W // 2, 180), "TAX INVOICE", font=bold, fill="black", anchor="mm")
    d.text((50, 220), f"Invoice No: {b['invoice_number']}", font=reg, fill="black")
    y, m, dd = b["invoice_date"].split("-")
    d.text((W - 50, 220), f"Date: {dd}/{m}/{y}", font=reg, fill="black", anchor="ra")
    d.text((50, 260), "Bill to:", font=bold, fill="black")
    d.text((50, 290), BUYER[0], font=reg, fill="black")
    d.text((50, 318), BUYER[2], font=small, fill="black")
    d.text((50, 342), f"GSTIN: {BUYER[1]}", font=reg, fill="black")

    cols = [50, 440, 540, 620, 740, W - 50]
    y0 = 390
    d.line((40, y0, W - 40, y0), fill="black", width=1)
    for x, h in zip(cols, ["Item", "HSN", "Qty", "Rate", "GST%", "Amount"]):
        d.text((x, y0 + 10), h, font=bold, fill="black", anchor="ra" if h == "Amount" else "la")
    y = y0 + 50
    d.line((40, y - 6, W - 40, y - 6), fill="black", width=1)
    for desc, hsn, qty, price, rate in b["items"]:
        amt = (Decimal(qty) * Decimal(price)).quantize(P)
        for x, v in zip(cols, [desc, hsn, str(qty), price, f"{rate}%", f"{amt:,.2f}"]):
            d.text((x, y), v, font=reg, fill="black", anchor="ra" if x == cols[-1] else "la")
        y += 38
    d.line((40, y + 4, W - 40, y + 4), fill="black", width=1)

    y += 24
    rows = [("Taxable value", f["taxable_value"])]
    for t in f["tax_lines"]:
        half = t["rate_percent"] / 2
        rows += [(f"CGST @{half:g}% on {Decimal(t['taxable_value']):,.2f}", t["cgst"]),
                 (f"SGST @{half:g}% on {Decimal(t['taxable_value']):,.2f}", t["sgst"])]
    for label, v in rows:
        d.text((560, y), label, font=reg, fill="black", anchor="ra")
        d.text((W - 50, y), f"{Decimal(v):,.2f}", font=reg, fill="black", anchor="ra")
        y += 34
    d.line((520, y, W - 40, y), fill="black", width=2)
    y += 12
    d.text((560, y), "Grand Total (Rs)", font=bold, fill="black", anchor="ra")
    d.text((W - 50, y), f"{Decimal(f['total_amount']):,.2f}", font=bold, fill="black", anchor="ra")

    d.text((50, H - 150), "Goods once sold will not be taken back. Subject to local jurisdiction.", font=small, fill="black")
    d.text((W - 50, H - 110), f"For {name}", font=reg, fill="black", anchor="ra")
    d.text((W - 50, H - 80), "Authorised Signatory", font=small, fill="black", anchor="ra")
    d.text((W // 2, H - 25), "SIMULATED demo bill made by Munshi AI scripts/make_demo_bills.py. Fictional supplier.",
           font=small, fill=(120, 120, 120), anchor="mm")

    if b.get("rotate"):  # looks re-photographed, so the image hash differs from any earlier photo
        img = img.rotate(b["rotate"], expand=True, fillcolor=(90, 80, 70))
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    expected = {"_note": "SIMULATED. Generated by scripts/make_demo_bills.py; edit the script, not this file. "
                         "Bills are processed in file-name order on a store seeded with fixtures/ledger_demo.json.",
                "seed_demo_ledger": True, "bills": {}}
    for b in BILLS:
        f = compute(b)
        draw(b, f).save(OUT / b["file"], optimize=True)
        expected["bills"][b["file"]] = {"status": b["expect"], "issues": b["issues"], "fields": f}
        print(f"{b['file']}: {b['expect']}  total {f['total_amount']}")
    (OUT / "expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
