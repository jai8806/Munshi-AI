import base64
import io
import json
import math
import shutil
import struct
import subprocess
import wave

import httpx
import pytest

from app import voice, whatsapp
from app.config import Settings
from app.models import ProcessResult
from tests.test_pipeline import extraction

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def wav_bytes(seconds=0.5, rate=24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                               for i in range(int(seconds * rate))))
    return buf.getvalue()


def result(status="posted", **kw):
    return ProcessResult("b1", status, extraction(**kw))


# ---------------------------------------------------------------- what is said

def test_hindi_posted_text_uses_computed_numbers():
    t = voice.voice_text(result(), "hi-IN")
    assert t == "Sri Lakshmi Traders का बिल मिल गया। कुल 11,800 रुपये, जिसमें जीएसटी 1,800 रुपये। खाते में चढ़ा दिया है।"


def test_english_and_other_statuses():
    assert "Total 11,800 rupees, including GST of 1,800" in voice.voice_text(result(), "en-IN")
    assert "accountant" in voice.voice_text(result("review"), "en-IN")
    assert "पहले ही" in voice.voice_text(result("duplicate"), "hi-IN")
    assert "साफ़ फ़ोटो" in voice.voice_text(result("rejected"), "hi-IN")


def test_unknown_language_falls_back_to_english():
    assert voice.voice_text(result(), "xx-IN").startswith("Got the bill")


def test_spoken_amounts_rounded_with_indian_grouping():
    assert voice._rupees("1234567.49") == "12,34,567"
    assert voice._rupees("999.50") == "1,000"


# ---------------------------------------------------------------- conversion

@needs_ffmpeg
def test_wav_to_ogg_opus_is_what_whatsapp_wants():
    ogg = voice.wav_to_ogg_opus(wav_bytes())
    assert ogg.startswith(b"OggS") and b"OpusHead" in ogg[:200]
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels",
                            "-of", "json", "pipe:0"], input=ogg, capture_output=True, check=True)
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream == {"codec_name": "opus", "channels": 1}


@needs_ffmpeg
def test_garbage_audio_raises_voice_error():
    with pytest.raises(voice.VoiceError):
        voice.wav_to_ogg_opus(b"not audio")


# ---------------------------------------------------------------- Sarvam call

@pytest.fixture
def settings(monkeypatch):
    s = Settings(sarvam_api_key="sk-test", sarvam_model="bulbul:v3", sarvam_speaker="kavitha",
                 voice_language="hi-IN", voice_replies=True)
    monkeypatch.setattr(voice, "get_settings", lambda: s)
    return s


def test_sarvam_request_shape(settings, monkeypatch):
    seen = {}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, headers=headers, json=json)
        return httpx.Response(200, json={"request_id": "r1", "audios": [base64.b64encode(b"WAVDATA").decode()]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(voice.httpx, "post", fake_post)
    assert voice.synthesize("नमस्ते", "hi-IN") == b"WAVDATA"
    assert seen["url"] == "https://api.sarvam.ai/text-to-speech"
    assert seen["headers"] == {"api-subscription-key": "sk-test"}
    assert seen["json"] == {"text": "नमस्ते", "language_code": "hi-IN", "model": "bulbul:v3",
                            "enable_preprocessing": True, "speech_sample_rate": 24000, "speaker": "kavitha"}


def test_sarvam_error_is_reported(settings, monkeypatch):
    monkeypatch.setattr(voice.httpx, "post", lambda *a, **k: httpx.Response(
        400, text='{"error":"speaker not valid for model, valid: shubh, ..."}'))
    with pytest.raises(voice.VoiceError, match="speaker not valid"):
        voice.synthesize("x", "hi-IN")


def test_missing_key_skips_voice(monkeypatch):
    monkeypatch.setattr(voice, "get_settings", lambda: Settings(sarvam_api_key=""))
    assert voice.send_voice_reply("9198", result()) is False


# ---------------------------------------------------------------- end to end (mocked network)

@needs_ffmpeg
def test_send_voice_reply_uploads_ogg_and_sends_audio(settings, monkeypatch):
    monkeypatch.setattr(voice, "synthesize", lambda text, lang: wav_bytes())
    sent = {}
    monkeypatch.setattr(whatsapp, "upload_media", lambda data, mime, name: sent.update(data=data, mime=mime) or "MEDIA1")
    monkeypatch.setattr(whatsapp, "send_audio", lambda to, mid: sent.update(to=to, mid=mid))
    assert voice.send_voice_reply("919800000000", result()) is True
    assert sent["mime"] == "audio/ogg" and sent["data"].startswith(b"OggS")
    assert sent["to"] == "919800000000" and sent["mid"] == "MEDIA1"


def test_voice_failure_never_breaks_text_reply(client, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "get_settings", lambda: Settings(voice_replies=True))

    def boom(*a, **k):
        raise RuntimeError("sarvam down")

    monkeypatch.setattr(voice, "synthesize", boom)
    client.post("/webhook", json={"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.v", "from": "919800000000", "type": "image", "image": {"id": "m1"}}]}}]}]})
    assert "Posted" in client.sent[-1][1]
    assert len(client.store.ledger) == 1


def test_voice_sent_after_text_when_enabled(client, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "get_settings", lambda: Settings(voice_replies=True))
    calls = []
    monkeypatch.setattr(voice, "send_voice_reply", lambda to, r: calls.append((to, r.status)) or True)
    client.post("/webhook", json={"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.v2", "from": "919800000000", "type": "image", "image": {"id": "m1"}}]}}]}]})
    assert calls == [("919800000000", "posted")]


def test_kannada_templates():
    assert voice.voice_text(result(), "kn-IN") == (
        "Sri Lakshmi Traders ಅವರ ಬಿಲ್ ಸಿಕ್ಕಿತು. ಒಟ್ಟು 11,800 ರೂಪಾಯಿ, ಅದರಲ್ಲಿ ಜಿಎಸ್‌ಟಿ 1,800 ರೂಪಾಯಿ. "
        "ಲೆಕ್ಕದ ಪುಸ್ತಕಕ್ಕೆ ಸೇರಿಸಿದ್ದೇನೆ.")
    assert "ಅಕೌಂಟೆಂಟ್" in voice.voice_text(result("review"), "kn-IN")
    assert "ಈಗಾಗಲೇ" in voice.voice_text(result("duplicate"), "kn-IN")
    assert voice.voice_text(result("rejected"), "kn-IN").startswith("ಕ್ಷಮಿಸಿ")


def test_every_language_has_every_status():
    keys = set(voice.TEMPLATES["en-IN"])
    assert all(set(t) == keys for t in voice.TEMPLATES.values())
