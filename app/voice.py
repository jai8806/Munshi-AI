"""One spoken reply after a bill is processed (Flow 1): Sarvam Bulbul TTS -> OGG/Opus -> WhatsApp.

The spoken text is a fixed template filled with numbers computed in code, never LLM output.
Voice is a bonus: any failure here is logged and the text reply (already sent) stands.

Sarvam request fields follow their official SDK (sarvamai 0.1.50, text_to_speech.convert):
text, language_code, speaker, model, pace, speech_sample_rate, enable_preprocessing, output_audio_codec.
"""
from __future__ import annotations

import base64
import logging
import subprocess
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

import httpx

from app.config import get_settings
from app.models import ProcessResult, money

log = logging.getLogger(__name__)

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"


class VoiceError(Exception):
    pass


# ---------------------------------------------------------------- what to say

def _rupees(v) -> str:
    """Whole rupees with Indian grouping, for speech: 11800.00 -> '11,800'."""
    m = money(v)
    if m is None:
        return ""
    whole = str(int(m.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
    if len(whole) > 3:
        head, tail, groups = whole[:-3], whole[-3:], []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join(([head] if head else []) + groups + [tail])
    return whole


TEMPLATES = {
    "hi-IN": {
        "posted": "{supplier} का बिल मिल गया। कुल {total} रुपये, जिसमें जीएसटी {gst} रुपये। खाते में चढ़ा दिया है।",
        "review": "{supplier} का बिल मिल गया, लेकिन कुछ बातें जाँचनी हैं। आपके अकाउंटेंट देखकर खाते में चढ़ाएँगे।",
        "duplicate": "{supplier} का यह बिल पहले ही आ चुका है, इसलिए दोबारा नहीं चढ़ाया।",
        "rejected": "माफ़ कीजिए, बिल पढ़ा नहीं जा सका। कृपया साफ़ फ़ोटो दोबारा भेजिए।",
        "unknown_supplier": "सप्लायर",
    },
    "en-IN": {
        "posted": "Got the bill from {supplier}. Total {total} rupees, including GST of {gst} rupees. Posted to your ledger.",
        "review": "Got the bill from {supplier}, but a few things need checking. Your accountant will review it before posting.",
        "duplicate": "This bill from {supplier} was already recorded, so I did not post it again.",
        "rejected": "Sorry, I could not read that bill. Please send a clearer photo.",
        "unknown_supplier": "the supplier",
    },
    # Spoken Kannada for a Karnataka shop owner: everyday words ("ಬಿಲ್", "ಅಕೌಂಟೆಂಟ್", "ಜಿಎಸ್‌ಟಿ")
    # rather than formal ones. Have a native speaker listen via scripts/try_voice.py --lang kn-IN.
    "kn-IN": {
        "posted": "{supplier} ಅವರ ಬಿಲ್ ಸಿಕ್ಕಿತು. ಒಟ್ಟು {total} ರೂಪಾಯಿ, ಅದರಲ್ಲಿ ಜಿಎಸ್‌ಟಿ {gst} ರೂಪಾಯಿ. ಲೆಕ್ಕದ ಪುಸ್ತಕಕ್ಕೆ ಸೇರಿಸಿದ್ದೇನೆ.",
        "review": "{supplier} ಅವರ ಬಿಲ್ ಸಿಕ್ಕಿತು, ಆದರೆ ಕೆಲವು ವಿವರಗಳನ್ನು ಪರಿಶೀಲಿಸಬೇಕು. ನಿಮ್ಮ ಅಕೌಂಟೆಂಟ್ ನೋಡಿದ ನಂತರ ಲೆಕ್ಕಕ್ಕೆ ಸೇರಿಸುತ್ತಾರೆ.",
        "duplicate": "{supplier} ಅವರ ಈ ಬಿಲ್ ಈಗಾಗಲೇ ಬಂದಿದೆ, ಅದಕ್ಕೆ ಮತ್ತೆ ಸೇರಿಸಿಲ್ಲ.",
        "rejected": "ಕ್ಷಮಿಸಿ, ಬಿಲ್ ಓದಲು ಆಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಸ್ಪಷ್ಟವಾದ ಫೋಟೋ ಮತ್ತೆ ಕಳುಹಿಸಿ.",
        "unknown_supplier": "ಸಪ್ಲೈಯರ್",
    },
}


def voice_text(result: ProcessResult, lang: str) -> str:
    t = TEMPLATES.get(lang) or TEMPLATES["en-IN"]
    b = result.extraction
    gst = sum((money(x) or Decimal("0")) for x in (b.cgst, b.sgst, b.igst, b.cess))
    return t[result.status].format(supplier=(b.supplier_name or t["unknown_supplier"]).strip(),
                                   total=_rupees(b.total_amount) or "0", gst=_rupees(gst) or "0")


# ---------------------------------------------------------------- synthesis & conversion

def synthesize(text: str, lang: str) -> bytes:
    """Sarvam Bulbul -> WAV bytes."""
    s = get_settings()
    if not s.sarvam_api_key:
        raise VoiceError("SARVAM_API_KEY is not set")
    body = {"text": text[:2500], "language_code": lang, "model": s.sarvam_model,
            "enable_preprocessing": True, "speech_sample_rate": 24000}
    if s.sarvam_speaker:
        body["speaker"] = s.sarvam_speaker
    try:
        r = httpx.post(SARVAM_TTS_URL, headers={"api-subscription-key": s.sarvam_api_key}, json=body, timeout=30)
    except httpx.HTTPError as e:
        raise VoiceError(f"Sarvam request failed: {e}") from e
    if r.status_code >= 400:
        # 400 on a wrong speaker lists the valid ones: surface it.
        raise VoiceError(f"Sarvam {r.status_code}: {r.text[:500]}")
    audios = r.json().get("audios") or []
    if not audios:
        raise VoiceError("Sarvam returned no audio")
    # One entry per input text; our replies are one short text, well under the 2,500-character limit.
    return base64.b64decode(audios[0])


def wav_to_ogg_opus(wav: bytes) -> bytes:
    """WhatsApp voice notes must be OGG container + Opus codec, mono."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
           "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "32k", "-application", "voip",
           "-f", "ogg", "pipe:1"]
    try:
        p = subprocess.run(cmd, input=wav, capture_output=True, timeout=30, check=False)
    except FileNotFoundError as e:
        raise VoiceError("ffmpeg is not installed") from e
    if p.returncode != 0 or not p.stdout.startswith(b"OggS"):
        raise VoiceError(f"ffmpeg failed: {p.stderr.decode(errors='replace')[:300]}")
    return p.stdout


# ---------------------------------------------------------------- send

def send_voice_reply(to: str, result: ProcessResult, lang: Optional[str] = None) -> bool:
    """Returns True if a voice note was sent. Never raises."""
    from app import whatsapp
    lang = lang or get_settings().voice_language
    try:
        text = voice_text(result, lang)
        ogg = wav_to_ogg_opus(synthesize(text, lang))
        media_id = whatsapp.upload_media(ogg, "audio/ogg", "munshi.ogg")
        whatsapp.send_audio(to, media_id)
        return True
    except Exception as e:  # noqa: BLE001  voice must never break the text flow
        log.warning("voice reply skipped: %s", e)
        return False
