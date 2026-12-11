"""Munshi AI: accountant dashboard.

    streamlit run dashboard/app.py

Talks only to the Munshi API (MUNSHI_API_URL, API_TOKEN). All numbers come from the
server, computed in code; this file only displays and sends accountant actions.
"""
from __future__ import annotations

import hmac
import json
import os
from datetime import date
from decimal import Decimal

import httpx
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

API = os.getenv("MUNSHI_API_URL", "http://localhost:8000").rstrip("/")
if "://" not in API:  # Render's private network gives host:port
    API = "http://" + API
HEADERS = {"X-API-Key": os.getenv("API_TOKEN", "")}
PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")

st.set_page_config(page_title="Munshi AI · Accountant", page_icon="🧾", layout="wide")

if PASSWORD and not st.session_state.get("authed"):
    st.title("🧾 Munshi AI · Accountant view")
    with st.form("login"):
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            if hmac.compare_digest(pw.encode(), PASSWORD.encode()):
                st.session_state["authed"] = True
                st.rerun()
            st.error("Wrong password.")
    st.stop()


# ---------------------------------------------------------------- API helpers

def get(path: str, **params):
    r = httpx.get(f"{API}{path}", headers=HEADERS, params=params, timeout=30)
    r.raise_for_status()
    return r


def post(path: str, body: dict) -> dict:
    r = httpx.post(f"{API}{path}", headers=HEADERS, json=body, timeout=30)
    r.raise_for_status()
    return r.json()


def inr(v) -> str:
    if v in (None, ""):
        return "—"
    amount = Decimal(str(v))
    whole, frac = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join(([head] if head else []) + groups + [tail])
    return f"{'-' if amount < 0 else ''}₹{whole}.{frac}"


def period_label(p: str) -> str:
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    try:
        return f"{months[int(p[:2]) - 1]} {p[2:]}"
    except (ValueError, IndexError):
        return p


try:
    summary = get("/api/summary").json()
except httpx.HTTPError as e:
    st.error(f"Can't reach the Munshi API at {API}: {e}")
    st.stop()

actor = st.sidebar.text_input("Reviewing as", value=st.session_state.get("actor", "accountant"))
st.session_state["actor"] = actor
st.sidebar.caption(f"API: {API}")
if st.sidebar.button("↻ Refresh"):
    st.rerun()
if summary.get("simulated"):
    with st.sidebar.expander("Rehearsal"):
        sure = st.checkbox("Wipe all bills and reload the demo ledger")
        if st.button("Reset demo data", disabled=not sure):
            res = httpx.post(f"{API}/api/demo/reset", headers=HEADERS, timeout=60)
            if res.status_code == 200:
                st.toast(f"Demo reset: {res.json()['seeded']} bills loaded", icon="🔄")
                st.rerun()
            else:
                st.error(res.json().get("detail", res.text))

# ---------------------------------------------------------------- header

st.title("🧾 Munshi AI · Accountant view")
st.caption("We prepare. The owner or their CA files.")
if summary.get("simulated"):
    st.info("**SIMULATED** · GSTR-2B and the seeded ledger are demo fixtures, not portal data.", icon="🧪")

bills = summary["bills"]
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Posted bills", bills.get("posted", 0))
c2.metric("Waiting for review", summary["open_reviews"])
c3.metric("Duplicates blocked", bills.get("duplicate", 0))
c4.metric("ITC in books", inr(summary["book_itc"]))
c5.metric(f"ITC at risk · {period_label(summary['period'])}", inr(summary["itc_at_risk"]))

tab_review, tab_itc, tab_3b, tab_ledger, tab_audit = st.tabs(
    [f"Review queue ({summary['open_reviews']})", "ITC at risk", "GSTR-3B & late fee", "Ledger", "Audit log"])

# ---------------------------------------------------------------- review queue

FIELD_LABELS = [
    ("supplier_name", "Supplier"), ("supplier_gstin", "Supplier GSTIN"),
    ("invoice_number", "Invoice no."), ("invoice_date", "Invoice date (YYYY-MM-DD)"),
    ("taxable_value", "Taxable value"), ("cgst", "CGST"), ("sgst", "SGST"),
    ("igst", "IGST"), ("cess", "Cess"), ("total_amount", "Total"),
]

with tab_review:
    items = get("/api/review").json()
    if not items:
        st.success("Nothing to review. Every bill so far passed the checks.")
    for item in items:
        bill = item["bill"]
        bid = bill["id"]
        conf = (bill.get("extraction") or {}).get("confidence", {})
        title = (f"{bill.get('supplier_name') or 'Unknown supplier'} · {bill.get('invoice_number') or 'no invoice no.'}"
                 f" · {inr(bill.get('total_amount'))}")
        with st.container(border=True):
            st.subheader(title)
            left, right = st.columns([2, 3])
            with left:
                try:
                    img = get(f"/api/bills/{bid}/image")
                    if img.headers.get("content-type", "").startswith("image/"):
                        st.image(img.content, use_container_width=True)
                    else:
                        st.download_button("Download bill (PDF)", img.content, file_name=f"{bid}.pdf", key=f"pdf-{bid}")
                except httpx.HTTPError:
                    st.caption("No image stored for this bill.")
            with right:
                for reason in item["reasons"]:
                    st.warning(reason["message"], icon="⚠️")
                notes = (bill.get("extraction") or {}).get("notes")
                if notes:
                    st.caption(f"Model notes: {notes}")

                with st.form(f"form-{bid}"):
                    edits = {}
                    cols = st.columns(2)
                    for i, (key, label) in enumerate(FIELD_LABELS):
                        c = conf.get(key)
                        flag = f"  ⚠ {c:.0%} sure" if isinstance(c, (int, float)) and c < 0.8 else ""
                        current = bill.get(key)
                        edits[key] = cols[i % 2].text_input(label + flag, value="" if current is None else str(current),
                                                             key=f"{bid}-{key}")
                    lines = (bill.get("extraction") or {}).get("tax_lines") or []
                    rates = sorted({l.get("rate_percent") for l in lines if l.get("rate_percent") is not None})
                    rate = st.selectbox("GST rate for the whole bill (leave blank for multi-rate bills)",
                                        options=[None, 0, 0.25, 3, 5, 12, 18, 28, 40],
                                        index=([None, 0, 0.25, 3, 5, 12, 18, 28, 40].index(rates[0])
                                               if len(rates) == 1 and rates[0] in (0, 0.25, 3, 5, 12, 18, 28, 40) else 0),
                                        key=f"{bid}-rate")
                    override = st.checkbox("Approve even if checks still fail (recorded in audit log)", key=f"{bid}-ovr")
                    note = st.text_input("Note", key=f"{bid}-note")
                    reject_reason = st.text_input("Reason, if rejecting", key=f"{bid}-rej")
                    a, r = st.columns(2)
                    do_approve = a.form_submit_button("✅ Approve and post", type="primary", use_container_width=True)
                    do_reject = r.form_submit_button("❌ Reject", use_container_width=True)

                if do_approve:
                    changed = {k: v.strip() for k, v in edits.items()
                               if v.strip() != ("" if bill.get(k) is None else str(bill.get(k)))}
                    res = post(f"/api/review/{bid}/approve",
                               {"actor": actor, "edits": changed, "rate_percent": rate,
                                "override": override, "note": note})
                    if res["ok"]:
                        st.toast(f"Posted: {res['message']}", icon="✅")
                        st.rerun()
                    else:
                        st.error(res["message"])
                        for i in res["issues"]:
                            st.write(f"• {i['message']}")
                if do_reject:
                    if not reject_reason.strip():
                        st.error("Give a reason so the owner knows why.")
                    else:
                        res = post(f"/api/review/{bid}/reject", {"actor": actor, "reason": reject_reason.strip()})
                        st.toast("Rejected", icon="❌")
                        st.rerun()

# ---------------------------------------------------------------- ITC at risk

STATUS_LABEL = {
    "matched": "✅ Matched", "value_mismatch": "⚠️ Value mismatch",
    "supplier_not_filed": "🔴 Supplier not filed", "not_in_2b": "🔴 Missing from 2B",
    "itc_not_available": "🔴 ITC not available", "not_in_books": "💡 In 2B, not in books",
}

with tab_itc:
    rec = get("/api/reconcile").json()
    st.subheader(f"Ledger vs GSTR-2B · {period_label(rec['period'])}" + (" · SIMULATED" if rec["simulated"] else ""))
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("ITC in books", inr(rec["book_itc"]))
    m2.metric("At risk", inr(rec["itc_at_risk"]))
    m3.metric("Matched, safe to claim", inr(rec["itc_safe"]))
    m4.metric("In 2B, missing from books", inr(rec["not_in_books_itc"]))

    if rec["by_supplier"]:
        st.markdown("#### Supplier-wise")
        st.dataframe(pd.DataFrame([{
            "Supplier": s["supplier_name"], "GSTIN": s["supplier_gstin"], "ITC at risk": inr(s["at_risk"]),
            "Bills": len(s["lines"]), "Problem": ", ".join(sorted({STATUS_LABEL[l["status"]] for l in s["lines"]})),
        } for s in rec["by_supplier"]]), hide_index=True, use_container_width=True)

    st.markdown("#### Every invoice")
    st.dataframe(pd.DataFrame([{
        "Status": STATUS_LABEL.get(l["status"], l["status"]), "Supplier": l["supplier_name"],
        "Invoice": l["invoice_number"], "Date": l["invoice_date"],
        "Taxable (books)": inr(l["book_taxable"]), "Taxable (2B)": inr(l["twob_taxable"]),
        "ITC (books)": inr(l["book_itc"]), "ITC (2B)": inr(l["twob_itc"]),
        "At risk": inr(l["at_risk"]), "Note": l["note"],
    } for l in rec["lines"]]), hide_index=True, use_container_width=True)

    st.markdown("#### Ask Munshi")
    st.caption("The reconciliation agent answers from the figures above. Any amount it didn't get from "
               "Munshi's code is rejected, and the next backend answers instead.")
    with st.form("ask"):
        q = st.text_input("Question", placeholder="Kaveri ka kitna atka hai? / Which supplier should I chase first?")
        asked = st.form_submit_button("Ask")
    if asked and q.strip():
        with st.spinner("Asking the agent…"):
            ans = post("/api/agent/ask", {"question": q, "owner_id": f"dashboard-{actor}"})
        st.info(ans["answer"])
        label = {"lyzr": "Lyzr agent", "gemini": "Gemini (fallback)", "template": "code summary (fallback)"}
        st.caption(f"Answered by: **{label.get(ans['source'], ans['source'])}**"
                   + (f" · skipped: {'; '.join(ans['skipped'])}" if ans["skipped"] else ""))

    if rec["nudges"]:
        st.markdown("#### Messages to send suppliers")
        st.caption("Drafted from the figures above. Copy and send on WhatsApp.")
        for n in rec["nudges"]:
            with st.expander(f"{n['supplier_name']} · {inr(n['at_risk'])}"):
                st.code(n["message"], language=None)

# ---------------------------------------------------------------- GSTR-3B & late fee

with tab_3b:
    g0 = get("/api/gstr3b").json()
    due = date.fromisoformat(g0["due"])
    st.subheader(f"GSTR-3B draft · {g0['period_label']} · due {due:%d %b %Y}"
                 + (" · SIMULATED" if g0["simulated"] else ""))
    st.caption("Prepared for the owner or their CA to check and file. Munshi does not file.")

    heads = [("igst", "IGST"), ("cgst", "CGST"), ("sgst", "SGST"), ("cess", "Cess")]
    rows = []
    for h, label in heads:
        out_t, itc_t, cash_t = (Decimal(g0["outward_tax"][h]), Decimal(g0["itc_claimable"][h]),
                                Decimal(g0["setoff"]["cash"][h]))
        rows.append({"Tax": label, "Output tax (3.1)": inr(out_t), "ITC claimable (4A)": inr(itc_t),
                     "Paid by ITC": inr(out_t - cash_t), "Pay in cash": inr(cash_t),
                     "ITC carried forward": inr(g0["setoff"]["carry_forward"][h])})
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    st.caption("Set-off order per Rule 88A: IGST credit first (IGST → CGST → SGST); "
               "CGST credit never pays SGST and vice versa.")

    cash_now = Decimal(g0["setoff"]["cash_total"])
    cash_rec = Decimal(g0["cash_total_if_recovered"])
    k1, k2, k3 = st.columns(3)
    k1.metric("Cash to pay now", inr(cash_now))
    k2.metric("If suppliers upload missing bills", inr(cash_rec),
              delta=f"-{inr(cash_now - cash_rec)}" if cash_now > cash_rec else None, delta_color="inverse")
    k3.metric("Outward taxable value", inr(g0["outward_taxable"]))
    for n in g0["notes"]:
        st.caption("• " + n)

    st.markdown("#### What filing on a given day costs")
    filed_on = st.date_input("File and pay on", value=max(date.today(), due),
                             format="DD/MM/YYYY")
    g = get("/api/gstr3b", filed_on=filed_on.isoformat()).json()
    e = g["estimate"]
    fee = e["late_fee"]
    f1, f2, f3, f4 = st.columns(4)
    f1.metric("Days late", e["days_late"])
    f2.metric("Late fee", inr(fee["total"]),
              help=f"{inr(fee['per_day_per_act'])}/day × {fee['days']} days per Act "
                   f"({', '.join(fee['acts'])}), capped at {inr(fee['cap_per_act'])} per Act ({fee['cap_label']}).")
    f3.metric("Interest @18% p.a.", inr(e["interest"]), help="On the cash tax, from the day after the due date.")
    f4.metric("Total to pay", inr(e["total_payable"]))
    if e["days_late"] == 0:
        st.success(f"On time. Each day after {due:%d %b} adds {inr(g['per_day']['late_fee'])} late fee "
                   f"(max {inr(g['per_day']['late_fee_cap'])}) + {inr(g['per_day']['interest'])} interest.")

    st.download_button("Download GSTR-3B draft (JSON, for CA review)",
                       json.dumps(get("/api/gstr3b/json").json(), indent=2).encode(),
                       file_name=f"gstr3b-draft-{g0['period']}.json")

    with st.expander("Late-fee calculator for any return"):
        c1, c2 = st.columns(2)
        days_in = c1.number_input("Days late", min_value=0, value=10, step=1)
        turnover_in = c2.number_input("Last year's aggregate turnover (₹)", min_value=0,
                                      value=int(Decimal(g0["prev_fy_turnover"])), step=100000)
        cash_in = c1.number_input("Tax paid in cash (₹)", min_value=0.0, value=float(cash_now), step=100.0)
        nil_in = c2.checkbox("Nil return (no tax payable)")
        calc = get("/api/late-fee", days_late=days_in, prev_fy_turnover=turnover_in,
                   nil_return=str(nil_in).lower(), cash_tax=f"{cash_in:.2f}").json()
        st.write(f"Late fee **{inr(calc['late_fee']['total'])}** "
                 f"({inr(calc['late_fee']['per_act'])} each under {' and '.join(calc['late_fee']['acts'])}, "
                 f"cap {inr(calc['late_fee']['cap_per_act'])} per Act: {calc['late_fee']['cap_label']}) "
                 f"+ interest **{inr(calc['interest'])}** = **{inr(calc['total'])}**")

# ---------------------------------------------------------------- ledger

with tab_ledger:
    rows = get("/api/ledger").json()
    if not rows:
        st.info("No ledger entries yet.")
    else:
        df = pd.DataFrame(rows)
        for col in ("taxable_value", "cgst", "sgst", "igst", "cess", "total_amount"):
            df[col] = df[col].map(lambda v: Decimal(str(v or 0)))
        df["month"] = df["entry_date"].str[:7]
        month = st.selectbox("Month", ["All"] + sorted(df["month"].unique(), reverse=True))
        view = df if month == "All" else df[df["month"] == month]

        t1, t2, t3 = st.columns(3)
        t1.metric("Purchases (taxable)", inr(sum(view["taxable_value"])))
        t2.metric("GST paid", inr(sum(view["cgst"] + view["sgst"] + view["igst"] + view["cess"])))
        t3.metric("Bills", len(view))

        show = view.sort_values("entry_date")[["entry_date", "party_name", "party_gstin", "invoice_number",
                                               "taxable_value", "cgst", "sgst", "igst", "total_amount", "itc_eligible"]]
        show = show.rename(columns={"entry_date": "Date", "party_name": "Supplier", "party_gstin": "GSTIN",
                                    "invoice_number": "Invoice", "taxable_value": "Taxable", "cgst": "CGST",
                                    "sgst": "SGST", "igst": "IGST", "total_amount": "Total", "itc_eligible": "ITC?"})
        display = show.copy()
        for c in ("Taxable", "CGST", "SGST", "IGST", "Total"):
            display[c] = display[c].map(inr)
        st.dataframe(display, hide_index=True, use_container_width=True)
        st.download_button("Download CSV", show.to_csv(index=False).encode(), file_name=f"ledger-{month}.csv")

# ---------------------------------------------------------------- audit

with tab_audit:
    log = get("/api/audit").json()
    if log:
        st.dataframe(pd.DataFrame([{
            "When (UTC)": e["at"][:19].replace("T", " "), "Who": e["actor"], "Action": e["action"],
            "Bill": (e.get("bill_id") or "")[:8], "Detail": str(e.get("detail") or ""),
        } for e in log]), hide_index=True, use_container_width=True)
    else:
        st.info("No activity yet.")
