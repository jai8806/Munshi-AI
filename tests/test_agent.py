from datetime import date

import httpx
import pytest

from app import agent_client as ac
from app.config import Settings
from app.db import MemoryStore
from app.demo import build_draft, run_reconciliation, seed_demo_ledger

TODAY = date(2026, 12, 11)


@pytest.fixture
def ctx():
    store = MemoryStore()
    seed_demo_ledger(store)
    return run_reconciliation(store), build_draft(store)


@pytest.fixture
def facts(ctx):
    recon, draft = ctx
    return ac.build_facts(recon, draft, "Sharma Kirana", TODAY)


def settings(**kw):
    base = dict(lyzr_api_key="lk", lyzr_agent_id="agent-1", gemini_api_key="gk", business_name="Sharma Kirana")
    return Settings(**{**base, **kw})


# ---------------------------------------------------------------- facts

def test_facts_carry_the_computed_figures(facts):
    assert facts["itc"]["at_risk"] == "₹4,320.00"
    assert facts["suppliers_at_risk"][0]["name"] == "Kaveri Biscuits Distributors"
    assert facts["gstr3b"]["cash_to_pay"] == "₹6,920.00"
    assert facts["gstr3b"]["days_left"] == 9
    assert facts["simulated"] is True


# ---------------------------------------------------------------- number guard

@pytest.mark.parametrize("reply", [
    "Kaveri Biscuits ka ₹2,160.00 atka hai. Send NUDGE.",
    "Kaveri owes you Rs 2,160 of GST credit.",            # same number, different formatting
    "Total at risk: 4,320.00 rupees",
    "Aapko ₹6,920.00 cash dena hai, 9 din bache hain.",   # small counts are fine
    "कावेरी का ₹2,160 अटका है।",
])
def test_grounded_replies_pass(reply, facts):
    assert ac.amounts_are_grounded(reply, facts) == (True, [])


@pytest.mark.parametrize("reply,bad", [
    ("Kaveri and Ganesh together: ₹3,600.00", ["3,600.00"]),    # the model added them up
    ("You'll save about Rs 4,000", ["4,000"]),                  # rounded/estimated
    ("Late fee for 10 days is ₹500.00", ["500.00"]),            # not in FACTS: model multiplied
])
def test_invented_amounts_rejected(reply, bad, facts):
    assert ac.amounts_are_grounded(reply, facts) == (False, bad)


# ---------------------------------------------------------------- Lyzr request

def test_lyzr_request_shape(monkeypatch):
    seen = {}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, headers=headers, json=json)
        return httpx.Response(200, json={"response": "ok", "message_id": "m1"})

    monkeypatch.setattr(ac, "get_settings", lambda: settings())
    monkeypatch.setattr(ac.httpx, "post", fake_post)
    assert ac.ask_lyzr("hello", session_id="wa-9198", user_id="9198") == "ok"
    assert seen["url"] == "https://agent-prod.studio.lyzr.ai/v3/inference/chat/"
    assert seen["headers"]["x-api-key"] == "lk"
    assert seen["json"] == {"agent_id": "agent-1", "session_id": "wa-9198", "message": "hello", "user_id": "9198"}


def test_lyzr_http_error_is_agent_error(monkeypatch):
    monkeypatch.setattr(ac, "get_settings", lambda: settings())
    monkeypatch.setattr(ac.httpx, "post", lambda *a, **k: httpx.Response(401, text="invalid api key"))
    with pytest.raises(ac.AgentError, match="401"):
        ac.ask_lyzr("x", session_id="s", user_id="u")


# ---------------------------------------------------------------- chain

def run(ctx, monkeypatch, lyzr, gemini, **kw):
    recon, draft = ctx
    monkeypatch.setattr(ac, "get_settings", lambda: settings(**kw))

    def wrap(v):
        def f(*a, **k):
            if isinstance(v, Exception):
                raise v
            return v
        return f

    monkeypatch.setattr(ac, "ask_lyzr", wrap(lyzr))
    monkeypatch.setattr(ac, "ask_gemini", wrap(gemini))
    return ac.answer_question("Kaveri ka kitna atka hai?", recon=recon, draft=draft, owner_id="9198", today=TODAY)


def test_lyzr_answer_used(ctx, monkeypatch):
    a = run(ctx, monkeypatch, "Kaveri ka ₹2,160.00 atka hai.\n[SIMULATED data for demo]", "unused")
    assert a.source == "lyzr" and a.rejected == []


def test_simulated_label_added_if_agent_forgets(ctx, monkeypatch):
    a = run(ctx, monkeypatch, "Kaveri ka ₹2,160.00 atka hai.", "unused")
    assert a.text.endswith("[SIMULATED data for demo]")


def test_falls_back_to_gemini_when_lyzr_down(ctx, monkeypatch):
    a = run(ctx, monkeypatch, ac.AgentError("Lyzr 503"), "Kaveri: ₹2,160.00")
    assert a.source == "gemini" and "Lyzr 503" in a.rejected[0]


def test_invented_number_from_lyzr_skipped(ctx, monkeypatch):
    a = run(ctx, monkeypatch, "Kaveri + Ganesh = ₹3,600.00", "Kaveri: ₹2,160.00")
    assert a.source == "gemini" and "invented amounts" in a.rejected[0]


def test_both_fail_gives_code_summary(ctx, monkeypatch):
    a = run(ctx, monkeypatch, ac.AgentError("down"), "About ₹4,000 at risk")
    assert a.source == "template"
    assert a.text.startswith("⚠️ ₹4,320.00 GST credit at risk")


def test_no_keys_still_answers(ctx, monkeypatch):
    recon, draft = ctx
    monkeypatch.setattr(ac, "get_settings", lambda: Settings())
    a = ac.answer_question("ITC?", recon=recon, draft=draft, owner_id="x", today=TODAY)
    assert a.source == "template" and len(a.rejected) == 2


# ---------------------------------------------------------------- WhatsApp & API

def test_free_text_on_whatsapp_goes_to_agent(client, monkeypatch):
    seed_demo_ledger(client.store)
    monkeypatch.setattr(ac, "get_settings", lambda: settings())
    monkeypatch.setattr(ac, "ask_lyzr", lambda *a, **k: "Kaveri ka ₹2,160.00 atka hai. Send NUDGE.")
    client.post("/webhook", json={"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.q", "from": "919800000000", "type": "text", "text": {"body": "Kaveri ka kitna atka hai?"}}]}}]}]})
    assert client.sent[-1][1].startswith("Kaveri ka ₹2,160.00 atka hai.")


def test_greeting_still_gets_help(client):
    client.post("/webhook", json={"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.h", "from": "919800000000", "type": "text", "text": {"body": "Namaste"}}]}}]}]})
    assert "Munshi" in client.sent[-1][1]


def test_api_agent_ask_reports_source(client, monkeypatch):
    seed_demo_ledger(client.store)
    monkeypatch.setattr(ac, "get_settings", lambda: settings())
    monkeypatch.setattr(ac, "ask_lyzr", lambda *a, **k: (_ for _ in ()).throw(ac.AgentError("not configured")))
    monkeypatch.setattr(ac, "ask_gemini", lambda *a, **k: "₹4,320.00 at risk.")
    body = client.post("/api/agent/ask", json={"question": "how much at risk?"}).json()
    assert body["source"] == "gemini" and body["skipped"] == ["lyzr: not configured"]
