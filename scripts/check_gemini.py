"""List the Flash models your GEMINI_API_KEY can use, so GEMINI_MODEL in .env is a real one.

    python scripts/check_gemini.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from google import genai  # noqa: E402

from app.config import get_settings  # noqa: E402

s = get_settings()
if not s.gemini_api_key:
    sys.exit("GEMINI_API_KEY is not set in .env")
client = genai.Client(api_key=s.gemini_api_key)
names = sorted(m.name.removeprefix("models/") for m in client.models.list() if "flash" in m.name)
for n in names:
    print(("* " if n == s.gemini_model else "  ") + n)
if s.gemini_model not in names:
    print(f"\nGEMINI_MODEL={s.gemini_model} is not in this list. Pick the newest non-preview Flash model.")
