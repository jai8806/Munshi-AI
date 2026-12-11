"""Check a deployed Munshi API end to end, without sending any WhatsApp message.

    python scripts/smoke_deployed.py https://munshi-api.onrender.com \
        --api-token ... --verify-token ... [--app-secret ...]

Exit code 0 only if every check passes. Run it before every rehearsal.
"""
import argparse
import hashlib
import hmac
import json
import sys
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("url")
p.add_argument("--api-token", required=True)
p.add_argument("--verify-token", required=True)
p.add_argument("--app-secret", help="WHATSAPP_APP_SECRET, to check signed webhook calls")
a = p.parse_args()
base = a.url.rstrip("/")
H = {"X-API-Key": a.api_token}
failures = 0


def check(name, ok, detail=""):
    global failures
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    failures += 0 if ok else 1


t = time.time()
r = httpx.get(f"{base}/health", timeout=90)
check("health", r.status_code == 200, f"{time.time() - t:.1f}s; over 5s means the instance was asleep")

r = httpx.get(f"{base}/webhook", params={"hub.mode": "subscribe", "hub.verify_token": a.verify_token,
                                         "hub.challenge": "munshi-123"}, timeout=20)
check("webhook verification (what Meta does)", r.status_code == 200 and r.text == "munshi-123", f"HTTP {r.status_code}")

r = httpx.get(f"{base}/api/summary", timeout=30)
check("API refuses calls without token", r.status_code == 401, f"HTTP {r.status_code}")

r = httpx.get(f"{base}/api/summary", headers=H, timeout=30)
ok = r.status_code == 200
check("API summary", ok, r.text[:120] if ok else f"HTTP {r.status_code}: {r.text[:200]}")
if ok:
    s = r.json()
    check("store reachable and ledger seeded", s.get("ledger_entries", 0) > 0, f"{s.get('ledger_entries')} entries")

r = httpx.get(f"{base}/api/reconcile", headers=H, timeout=30)
check("reconciliation", r.status_code == 200, f"ITC at risk {r.json().get('itc_at_risk')}" if r.status_code == 200 else r.text[:200])

r = httpx.get(f"{base}/api/gstr3b", headers=H, timeout=30)
check("GSTR-3B draft", r.status_code == 200, f"cash {r.json()['setoff']['cash_total']}" if r.status_code == 200 else r.text[:200])

if a.app_secret:
    body = json.dumps({"entry": []}).encode()
    r = httpx.post(f"{base}/webhook", content=body, headers={"Content-Type": "application/json"}, timeout=20)
    check("webhook rejects unsigned POST", r.status_code == 401, f"HTTP {r.status_code}")
    sig = "sha256=" + hmac.new(a.app_secret.encode(), body, hashlib.sha256).hexdigest()
    r = httpx.post(f"{base}/webhook", content=body,
                   headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig}, timeout=20)
    check("webhook accepts signed POST", r.status_code == 200, f"HTTP {r.status_code}")

print(f"\n{'All checks passed.' if not failures else f'{failures} check(s) failed.'}")
sys.exit(1 if failures else 0)
