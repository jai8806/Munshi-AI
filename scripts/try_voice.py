"""Hear the voice reply before deploying: calls Sarvam with your key and writes an OGG/Opus file.

    python scripts/try_voice.py                      # demo 'posted' reply in VOICE_LANGUAGE
    python scripts/try_voice.py --lang en-IN --status review
    python scripts/try_voice.py --text "कुछ भी बोलो"   # any text

Writes munshi_voice.ogg (the exact bytes WhatsApp would get). Open it in any audio player.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import voice  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.models import BillExtraction, ProcessResult  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--lang", default=get_settings().voice_language)
p.add_argument("--status", default="posted", choices=["posted", "review", "duplicate", "rejected"])
p.add_argument("--text")
p.add_argument("--out", default="munshi_voice.ogg")
a = p.parse_args()

text = a.text or voice.voice_text(ProcessResult("demo", a.status, BillExtraction(
    supplier_name="Sri Lakshmi Traders", total_amount=11800, cgst=900, sgst=900)), a.lang)
print("Saying:", text)
try:
    ogg = voice.wav_to_ogg_opus(voice.synthesize(text, a.lang))
except voice.VoiceError as e:
    sys.exit(f"Failed: {e}")
Path(a.out).write_bytes(ogg)
print(f"Wrote {a.out} ({len(ogg) // 1024} KB)")
