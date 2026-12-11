# Bill photos for testing Flow 1

Two folders, each run on its own in-memory store by `python scripts/check_bills.py`
(real Gemini, needs `GEMINI_API_KEY` and `GEMINI_MODEL` in `.env`). Files run in name order, so a
later photo of the same bill should come back as a duplicate.

## demo/ (SIMULATED, committed)
Made by `python scripts/make_demo_bills.py`; edit that script, not the PNGs or `expected.json`.
The folder is seeded with the demo ledger first, like the deployed app after a demo reset.

| File | Expected | Why |
|---|---|---|
| 01_clean.png | posted | valid GSTIN, two GST rates, maths adds up |
| 02_wrong_gstin.png | review | supplier GSTIN checksum is wrong |
| 03_duplicate_sri_lakshmi.png | duplicate | re-print of seeded bill SLT/26-27/0042 (Rs 11,800) |
| 04_total_wrong.png | review | grand total Rs 100 more than taxable + tax |

New bills are dated December 2026, so posting them leaves November's Rs 4,320 ITC at risk unchanged.
These are also the bills to keep on the demo phone.

## real/ (NOT committed)
The repo is public and real bills carry real suppliers' GSTINs, so everything in `real/` except
this README's sibling `expected.example.json` is gitignored. Keep the photos on your machine.

1. Put 8 to 10 photos here, taken on a phone the way a shop owner would: a few clean printed
   bills, at least two handwritten ones, one at an angle or in poor light, and the same bill
   photographed twice.
2. Copy `expected.example.json` to `expected.json` and fill in, from the paper bill, the status
   you expect and the GSTIN, invoice number, date, taxable value and total. Bills left out are
   still run and printed, just not judged.
3. `python scripts/check_bills.py fixtures/bills/real`. Every FAIL line says which field was
   misread or which check did not fire.
