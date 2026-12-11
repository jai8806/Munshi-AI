"""Run Flow 1 on local bill photos without WhatsApp: useful for tuning extraction on real bills.

    python scripts/try_bill.py fixtures/bills/*.jpg

Uses the in-memory store unless SUPABASE_* is set, so you can see duplicate detection across files.
"""
import mimetypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.db import get_store  # noqa: E402
from app.extract import get_extractor  # noqa: E402
from app.pipeline import process_bill  # noqa: E402

if len(sys.argv) < 2:
    sys.exit(__doc__)

store, extractor = get_store(), get_extractor()
for path in sys.argv[1:]:
    p = Path(path)
    mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
    r = process_bill(p.read_bytes(), mime, store=store, extractor=extractor,
                     buyer_gstin=get_settings().business_gstin, wa_from="local")
    print(f"\n=== {p.name}: {r.status.upper()} ===")
    print(r.reply_text)
    print("confidence:", r.extraction.confidence.model_dump())
    if r.extraction.notes:
        print("model notes:", r.extraction.notes)
