"""GSTR-3B draft, set-off, late fee and interest. Hand calculations for the demo shop, Nov 2026:

Output tax (sales fixture): 5% on 1,20,000 = 6,000; 18% on 40,000 = 7,200  -> CGST 6,600 + SGST 6,600
Claimable ITC (as per 2B):  CGST = 900 + 500 + 150 + 1,350 + 240 (Nandini, 2B value) = 3,140; SGST same
Cash:                        3,460 + 3,460 = 6,920
If at-risk bills recovered:  CGST/SGST credit 4,580 each, IGST 1,440 (Ganesh)
   IGST 1,440 -> CGST (Rule 88A)   CGST due 5,160 - 4,580 = 580;  SGST due 6,600 - 4,580 = 2,020
   Cash 2,600 = 6,920 - 4,320
Due 20 Dec 2026. Filed 30 Dec: 10 days -> late fee 25 x 10 x 2 Acts = 500;
   interest 6,920 x 18% x 10 / 365 = 34.126 -> 34.13; total 7,454.13
"""
from datetime import date
from decimal import Decimal

import pytest

from app.db import MemoryStore
from app.demo import run_reconciliation, seed_demo_ledger
from app.returns import (
    build_gstr3b,
    due_date,
    gstr3b_json,
    interest,
    late_fee,
    load_sales,
    owner_due_message,
    set_off,
)

D = Decimal
ZERO = {"igst": D("0"), "cgst": D("0"), "sgst": D("0"), "cess": D("0")}


def heads(**kw):
    return {**ZERO, **{k: D(str(v)) for k, v in kw.items()}}


@pytest.fixture
def draft():
    store = MemoryStore()
    seed_demo_ledger(store)
    return build_gstr3b(run_reconciliation(store), load_sales(), "29ABRPS4821K1ZW")


# ---------------------------------------------------------------- late fee

@pytest.mark.parametrize("days,nil,turnover,total", [
    (0, False, 9_600_000, "0.00"),
    (1, False, 9_600_000, "50.00"),            # Rs 50/day = 25 CGST + 25 SGST
    (10, False, 9_600_000, "500.00"),
    (40, False, 9_600_000, "2000.00"),         # 1,000 per Act cap reached exactly
    (365, False, 9_600_000, "2000.00"),
    (365, False, 15_000_000, "2000.00"),       # exactly 1.5 crore is in the lower band
    (365, False, 15_000_001, "5000.00"),
    (365, False, 60_000_000, "10000.00"),
    (10, True, 9_600_000, "200.00"),           # nil return: Rs 20/day
    (30, True, 9_600_000, "500.00"),           # nil cap 250 per Act
])
def test_late_fee(days, nil, turnover, total):
    assert late_fee(days, nil_return=nil, prev_fy_turnover=D(turnover)).total == D(total)


def test_late_fee_split_per_act():
    f = late_fee(10, nil_return=False, prev_fy_turnover=D(9_600_000))
    assert f.per_act == D("250.00") and f.acts == ["CGST", "SGST"]


# ---------------------------------------------------------------- interest

def test_interest_18_percent_simple():
    assert interest(D("6920.00"), 10) == D("34.13")
    assert interest(D("100000.00"), 365) == D("18000.00")


def test_no_interest_when_on_time_or_nothing_to_pay():
    assert interest(D("6920.00"), 0) == 0
    assert interest(D("0.00"), 30) == 0


# ---------------------------------------------------------------- set-off

def test_cgst_credit_cannot_pay_sgst():
    s = set_off(heads(sgst=100), heads(cgst=100))
    assert s.cash["sgst"] == D("100") and s.carry_forward["cgst"] == D("100")


def test_igst_credit_used_first_rule_88a():
    s = set_off(heads(cgst=100), heads(igst=100, cgst=100))
    assert s.used[0] == ("igst", "cgst", D("100"))
    assert s.cash_total == 0 and s.carry_forward["cgst"] == D("100")


def test_cgst_and_sgst_credit_can_pay_igst():
    s = set_off(heads(igst=200), heads(cgst=100, sgst=100))
    assert s.cash_total == 0


def test_cess_only_against_cess():
    s = set_off(heads(cgst=50, cess=10), heads(cess=60))
    assert s.cash["cgst"] == D("50") and s.carry_forward["cess"] == D("50")


# ---------------------------------------------------------------- the demo draft

def test_due_date():
    assert due_date("112026") == date(2026, 12, 20)
    assert due_date("122026") == date(2027, 1, 20)


def test_demo_draft_matches_hand_calculation(draft):
    assert draft.outward_tax == heads(cgst=6600, sgst=6600)
    assert draft.itc_claimable == heads(cgst=3140, sgst=3140)
    assert draft.setoff.cash == heads(cgst=3460, sgst=3460)
    assert draft.setoff.cash_total == D("6920.00")
    assert draft.itc_if_recovered == heads(igst=1440, cgst=4580, sgst=4580)
    assert draft.setoff_if_recovered.cash == heads(cgst=580, sgst=2020)
    assert draft.setoff_if_recovered.cash_total == D("2600.00")
    assert draft.due == date(2026, 12, 20) and not draft.nil_return


def test_demo_filed_ten_days_late(draft):
    e = draft.estimate(date(2026, 12, 30))
    assert e["days_late"] == 10
    assert e["late_fee"]["total"] == "500.00"
    assert e["interest"] == "34.13"
    assert e["total_payable"] == "7454.13"


def test_on_time_costs_only_tax(draft):
    e = draft.estimate(date(2026, 12, 20))
    assert e["days_late"] == 0 and e["total_payable"] == "6920.00"


def test_json_draft_shape(draft):
    j = gstr3b_json(draft)
    assert j["ret_period"] == "112026"
    assert j["sup_details"]["osup_det"] == {"txval": 160000.0, "iamt": 0.0, "camt": 6600.0, "samt": 6600.0, "csamt": 0.0}
    oth = [x for x in j["itc_elg"]["itc_avl"] if x["ty"] == "OTH"][0]
    assert oth["camt"] == 3140.0 and oth["samt"] == 3140.0
    assert "Not filed" in j["_draft"] and "SIMULATED" in j["_draft"]


def test_owner_message_before_due(draft):
    msg = owner_due_message(draft, date(2026, 12, 11))
    assert "due 20 Dec 2026 (9 days left)" in msg
    assert "= ₹6,920.00 to pay in cash" in msg
    assert "₹50.00 late fee (max ₹2,000.00) + ₹3.41 interest" in msg
    assert "you pay ₹4,320.00 less (₹2,600.00)" in msg
    assert "SIMULATED" in msg


def test_owner_message_after_due(draft):
    msg = owner_due_message(draft, date(2026, 12, 30))
    assert "10 days late" in msg
    assert "late fee ₹500.00 + interest ₹34.13. Total ₹7,454.13" in msg


# ---------------------------------------------------------------- API & WhatsApp

def test_api_gstr3b(client):
    seed_demo_ledger(client.store)
    body = client.get("/api/gstr3b", params={"filed_on": "2026-12-30"}).json()
    assert body["setoff"]["cash_total"] == "6920.00"
    assert body["estimate"]["total_payable"] == "7454.13"
    assert body["per_day"]["late_fee"] == "50.00"
    j = client.get("/api/gstr3b/json").json()
    assert j["sup_details"]["osup_det"]["camt"] == 6600.0


def test_api_late_fee_calculator(client):
    r = client.get("/api/late-fee", params={"days_late": 10, "prev_fy_turnover": 9600000, "cash_tax": "6920"}).json()
    assert r["late_fee"]["total"] == "500.00" and r["interest"] == "34.13" and r["total"] == "534.13"


def test_whatsapp_3b_command(client):
    seed_demo_ledger(client.store)
    client.post("/webhook", json={"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.3b", "from": "919800000000", "type": "text", "text": {"body": "3B"}}]}}]}]})
    assert "GSTR-3B for Nov 2026" in client.sent[-1][1] and "₹6,920.00" in client.sent[-1][1]


def test_demo_reset_only_in_demo_mode(client, monkeypatch):
    import app.api as api
    from app.config import Settings
    seed_demo_ledger(client.store)
    client.store.audit("x", None, {})
    monkeypatch.setattr(api, "get_settings", lambda: Settings(demo_seed=False))
    assert client.post("/api/demo/reset").status_code == 403
    monkeypatch.setattr(api, "get_settings", lambda: Settings(demo_seed=True))
    assert client.post("/api/demo/reset").json() == {"ok": True, "seeded": 7}
    assert len(client.store.ledger) == 7 and len(client.store.audit_log) == 1  # just the seed entry
