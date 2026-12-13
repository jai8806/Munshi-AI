"""Meta WhatsApp Cloud API: send text, download media, verify webhook signatures.

Test-number limits: max 5 verified recipients, and free-form replies only within 24h of the
user's last message. Start every demo by messaging the bot first.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from collections import deque
from datetime import datetime, timezone

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

# Recent webhook and send outcomes, newest last, for GET /api/whatsapp/status. In memory only:
# a restart clears it. Phone numbers are cut to their last 4 digits; secrets and tokens never go in.
EVENTS: deque = deque(maxlen=40)


def note(kind: str, **detail) -> None:
    EVENTS.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **detail})


def last4(number: str | None) -> str:
    return f"…{number[-4:]}" if number else "?"


def _graph(path: str) -> str:
    s = get_settings()
    return f"https://graph.facebook.com/{s.graph_api_version}/{path}"


def _auth() -> dict:
    # Strip what a paste into the host's env editor tends to add: whitespace, or a "Bearer " prefix.
    token = get_settings().whatsapp_token.strip().removeprefix("Bearer ").strip()
    return {"Authorization": f"Bearer {token}"}


def secret_fingerprint(secret: str) -> str:
    """First 8 hex of SHA-256: lets you compare two secrets in a log without printing either."""
    return hashlib.sha256(secret.encode()).hexdigest()[:8]


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    """Check X-Hub-Signature-256. If no app secret is configured (local dev), accept."""
    configured = get_settings().whatsapp_app_secret
    secret = configured.strip()   # a space or newline pasted into the host's env editor breaks every check
    if not secret:
        return True
    if not header or not header.startswith("sha256="):
        log.warning("webhook rejected: no X-Hub-Signature-256 header")
        note("webhook_rejected", reason="no signature header")
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if hmac.compare_digest(expected, header.removeprefix("sha256=")):
        return True
    # Never log the secret. Length (an app secret is 32), a fingerprint and stray whitespace are enough
    # to tell a wrong value from a mangled one.
    log.warning("webhook rejected: signature mismatch. WHATSAPP_APP_SECRET has %d chars (Meta's are 32), "
                "fingerprint %s%s", len(secret), secret_fingerprint(secret),
                ", had spaces/newlines around it" if configured != secret else "")
    note("webhook_rejected", reason="signature mismatch", secret_chars=len(secret),
         secret_fingerprint=secret_fingerprint(secret))
    return False


def send_text(to: str, body: str) -> None:
    s = get_settings()
    if not s.whatsapp_token:
        log.info("[whatsapp disabled] to %s: %s", to, body)
        return
    payload = {"messaging_product": "whatsapp", "to": to, "type": "text",
               "text": {"preview_url": False, "body": body[:4096]}}
    r = httpx.post(_graph(f"{s.whatsapp_phone_number_id}/messages"), headers=_auth(), json=payload, timeout=20)
    if r.status_code >= 400:
        # Most common: recipient not in the test number's allowed list, or 24h window closed.
        log.error("WhatsApp send failed %s: %s", r.status_code, r.text)
        note("send_failed", to=last4(to), status=r.status_code, error=r.text[:500])
    else:
        note("sent", to=last4(to))
    r.raise_for_status()


def upload_media(data: bytes, mime_type: str, filename: str) -> str:
    """Upload bytes to WhatsApp; returns the media ID to send."""
    s = get_settings()
    r = httpx.post(_graph(f"{s.whatsapp_phone_number_id}/media"), headers=_auth(),
                   data={"messaging_product": "whatsapp", "type": mime_type},
                   files={"file": (filename, data, mime_type)}, timeout=60)
    if r.status_code >= 400:
        log.error("WhatsApp media upload failed %s: %s", r.status_code, r.text)
    r.raise_for_status()
    return r.json()["id"]


def send_audio(to: str, media_id: str) -> None:
    s = get_settings()
    payload = {"messaging_product": "whatsapp", "to": to, "type": "audio", "audio": {"id": media_id}}
    r = httpx.post(_graph(f"{s.whatsapp_phone_number_id}/messages"), headers=_auth(), json=payload, timeout=20)
    if r.status_code >= 400:
        log.error("WhatsApp audio send failed %s: %s", r.status_code, r.text)
    r.raise_for_status()


def download_media(media_id: str) -> tuple[bytes, str]:
    """Media ID -> (bytes, mime type). The lookup URL is short-lived, so fetch it right away."""
    meta = httpx.get(_graph(media_id), headers=_auth(), timeout=20)
    meta.raise_for_status()
    info = meta.json()
    data = httpx.get(info["url"], headers=_auth(), timeout=60, follow_redirects=True)
    data.raise_for_status()
    return data.content, info.get("mime_type", "image/jpeg")


def check_token() -> dict:
    """Ask Meta about the configured phone number with the configured token. Says whether the token
    works; returns Meta's answer, never the token."""
    s = get_settings()
    if not (s.whatsapp_token and s.whatsapp_phone_number_id):
        return {"ok": False, "detail": "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID not set"}
    t = s.whatsapp_token.strip().removeprefix("Bearer ").strip()
    try:
        r = httpx.get(_graph(s.whatsapp_phone_number_id), headers=_auth(),
                      params={"fields": "display_phone_number,status"}, timeout=20)
    except httpx.HTTPError as e:
        return {"ok": False, "detail": f"request failed: {e}"}
    return {"ok": r.status_code == 200, "status": r.status_code, "meta_response": r.text[:500],
            "token_chars": len(t), "token_starts_with_EAA": t.startswith("EAA"),
            "token_had_extra_text": t != s.whatsapp_token}
