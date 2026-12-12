"""Check extraction and validation on a folder of bill photos, with real Gemini.

    python scripts/check_bills.py                       # fixtures/bills/demo and fixtures/bills/real
    python scripts/check_bills.py fixtures/bills/real   # one folder

Each folder runs on its own in-memory store (Supabase is never touched), in file-name order, so a
later photo of the same bill is caught as a duplicate. Results are compared with the folder's
expected.json (see app/billcheck.py). Exit code 1 if any judged bill does not match.
Needs GEMINI_API_KEY and GEMINI_MODEL in .env.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.billcheck import bill_files, report, run_folder  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.extract import get_extractor  # noqa: E402

folders = [Path(a) for a in sys.argv[1:]] or [ROOT / "fixtures/bills/demo", ROOT / "fixtures/bills/real"]
extractor = get_extractor()
failed = False
for folder in folders:
    if not folder.is_dir() or not bill_files(folder):
        print(f"\n## {folder}: no bill photos, skipped")
        continue
    print(f"\n## {folder}")
    outcomes = run_folder(folder, extractor, get_settings().business_gstin)
    print(report(outcomes))
    failed |= any(o.judged and not o.ok for o in outcomes)
sys.exit(1 if failed else 0)
