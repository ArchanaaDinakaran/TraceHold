"""TraceHold investigator console (Streamlit).

Run:  streamlit run app.py
"""
from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from tracehold import settings, store  # noqa: E402
from tracehold.banks import bank_name  # noqa: E402
from tracehold.ingest import SUPPORTED, parse_statement  # noqa: E402
from tracehold.pipeline import case_meta, load_case, plan_case  # noqa: E402
from tracehold.trace import RULES  # noqa: E402

DATA, WORK = ROOT / "data", ROOT / "output" / "app"
RULE_LABELS = {"proportional": "Proportional (pro-rata) — default", "fifo": "FIFO (first in, first out)",
               "libr": "LIBR — victim's maximum claim", "taint_first": "Taint-first — victim's minimum claim"}
RISK_COLOR = {"HIGH": "#d03b3b", "MEDIUM": "#ec835a", "LOW": "#b9b8b2"}
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]

st.set_page_config(page_title="TraceHold — Mule Money Trail & Hold Planner", page_icon="🔎", layout="wide")
st.markdown("""<style>
.block-container {padding-top: 1.2rem;}
div[data-testid="stMetricValue"] {font-size: 1.5rem;}
</style>""", unsafe_allow_html=True)


# ------------------------------------------------------------------ helpers
def rupee(x) -> str:
    try:
        return f"₹{float(x):,.0f}"
    except (TypeError, ValueError):
        return "—"


def ensure_demo_data():
    if not (DATA / "statements" / "ring1_batch1").exists():
        from tracehold.generator import build_default_world
        build_default_world(out_dir=DATA)
    if not (DATA / "eval.json").exists():
        from tracehold.detect import evaluate
        m = evaluate(str(DATA / "ground_truth"))
        m["rules"].pop("false_positives", None)
        (DATA / "eval.json").write_text(json.dumps(m, default=str), encoding="utf-8")


@st.cache_resource(show_spinner=False)
def boot(home: str):
    """One-time setup: database + user accounts (from secrets if configured, else demo accounts)."""
    store.init()
    users = None
    try:
        if "users" in st.secrets:
            users = {u: dict(v) for u, v in st.secrets["users"].items()}
    except Exception:  # noqa: BLE001  (no secrets file)
        users = None
    store.ensure_users(users or store.DEMO_USERS)
    return users is None          # True = demo mode (show demo credentials)


@st.cache_resource(show_spinner=False, max_entries=16)
def cached_case(case_id: int, stmt_paths: tuple, complaint_paths: tuple, signature: tuple):
    return load_case([], [Path(c) for c in complaint_paths], store.case_dir(case_id) / "audit.jsonl",
                     actor=st.session_state.user["username"], statement_paths=[Path(p) for p in stmt_paths],
                     log_ingest=False)


@st.cache_resource(show_spinner=False, max_entries=64)
def cached_plan(key: tuple, as_of_iso: str | None, rule: str, delay: int):
    case = cached_case(*key)
    as_of = datetime.fromisoformat(as_of_iso) if as_of_iso else None
    return plan_case(case, as_of=as_of, rule=rule, response_delay_min=delay,
                     actor=st.session_state.user["username"])


@st.cache_data(show_spinner=False)
def victim_debits(path: str, sha: str) -> pd.DataFrame:
    s = parse_statement(path)
    d = s.rows[s.rows.direction == "D"][["ts", "amount", "ref", "narration"]].copy()
    return d.sort_values("ts", ascending=False).reset_index(drop=True)


@st.cache_data(show_spinner=False)
def statement_head(path: str, sha: str) -> dict:
    s = parse_statement(path)
    return {"account": s.account, "holder": s.holder, "bank": s.bank, "rows": s.recon["rows"],
            "reconciled": s.recon["passed"]}


def open_case(cid: int | None, as_of_mode="golden"):
    st.session_state.case_id = cid
    st.session_state.as_of_mode = as_of_mode
    for k in ("as_of", "report_dir"):
        st.session_state.pop(k, None)


def logout():
    for k in list(st.session_state.keys()):
        del st.session_state[k]


demo_mode = boot(str(store.home()))

# ------------------------------------------------------------------ login
if "user" not in st.session_state:
    st.title("🔎 TraceHold")
    st.caption("Money-mule trail & hold planner · PS-06 prototype · SYNTHETIC DATA")
    c1, c2 = st.columns([1, 1])
    with c1:
        with st.form("login"):
            u = st.text_input("Username")
            p = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                user = store.verify_user(u, p)
                if user:
                    st.session_state.user = user
                    st.rerun()
                else:
                    st.error("Wrong username or password.")
        if demo_mode:
            st.info(f"**Demo accounts**  \nInvestigating Officer: `officer` / `{store.DEMO_PASSWORD}`  \n"
                    f"Supervisor (sees all cases): `supervisor` / `{store.DEMO_PASSWORD}`")
    with c2:
        st.markdown("**Where is the victim's money right now, how much can we lawfully hold, and what does every "
                    "hour of delay cost?**")
        st.markdown("1. **Ingest & verify:** CSV, Excel and PDF statements from different banks; balances "
                    "reconciled row by row; SHA-256 fingerprints; tamper-evident audit log.\n"
                    "2. **Trace & detect:** cross-bank matching; victim money traced under 4 legal rules; mule "
                    "accounts scored with plain-English reasons.\n"
                    "3. **Act:** amount-only lien plan, prospective holds, minimum-cost cut, next statements to "
                    "request, draft notices and a PDF case report.")
    st.stop()

user = st.session_state.user
st.sidebar.title("🔎 TraceHold")
st.sidebar.caption(f"Signed in as **{user['name']}** ({user['role']})")
st.sidebar.button("Sign out", on_click=logout, key="logout")

# ------------------------------------------------------------------ case list
if not st.session_state.get("case_id"):
    st.title("Cases")
    st.warning("SYNTHETIC DATA · PROTOTYPE. Not connected to any bank or police system. Not legal advice.", icon="⚠️")
    c1, c2 = st.columns([2, 1])
    with c2:
        st.markdown("#### New case")
        with st.form("new_case", clear_on_submit=True):
            title = st.text_input("Case title", placeholder="e.g. Investment fraud, Ack 33100… (Velachery)")
            station = st.text_input("Police station / unit", placeholder="e.g. Cyber Crime PS, Chennai")
            if st.form_submit_button("Create case", type="primary") and title.strip():
                cid = store.create_case(title, user, station)
                open_case(cid)
                st.rerun()
        st.markdown("#### Try the demo")
        if st.button("▶ Create demo case", key="create_demo", width="stretch",
                     help="Synthetic case: 12 statements (CSV, Excel, PDF) from 4 banks and 2 complaints"):
            with st.spinner("Generating synthetic bank data…"):
                ensure_demo_data()
                cid = store.create_demo_case(user, DATA)
            open_case(cid)
            st.rerun()
    with c1:
        cases = store.list_cases(user)
        if not cases:
            st.info("No cases yet. Create one, or start with the demo case.")
        else:
            df = pd.DataFrame(cases)
            df["Case"] = df.id.map(lambda i: f"TH-{i:04d}")
            st.dataframe(df[["Case", "title", "station", "status", "n_stmt", "n_comp", "created_by", "created_at"]]
                         .rename(columns={"title": "Title", "station": "Station", "status": "Status",
                                          "n_stmt": "Statements", "n_comp": "Complaints", "created_by": "Created by",
                                          "created_at": "Created"}), hide_index=True, width="stretch")
            pick = st.selectbox("Open case", [c["id"] for c in cases],
                                format_func=lambda i: next(f"TH-{c['id']:04d} · {c['title']}" for c in cases
                                                           if c["id"] == i))
            if st.button("Open", type="primary", key="open_case"):
                open_case(pick)
                st.rerun()
    st.stop()

# ------------------------------------------------------------------ case workspace
cid = st.session_state.case_id
crec = store.get_case(cid)
if not crec or not store.can_open(user, crec):
    st.error("This case does not exist or you do not have access to it.")
    open_case(None)
    st.stop()

st.sidebar.markdown(f"**TH-{cid:04d}** · {crec['title']}")
st.sidebar.button("← All cases", key="back", on_click=open_case, args=(None,))
status = st.sidebar.selectbox("Case status", store.STATUSES, index=store.STATUSES.index(crec["status"]),
                              key=f"status_{cid}")
if status != crec["status"]:
    store.set_status(cid, status, user)
    st.rerun()

stmt_files = store.files(cid, "statement")
comp_files = store.files(cid, "complaint")


def add_section():
    up_col, comp_col = st.columns(2)
    with up_col:
        st.markdown("#### Add bank statements")
        ups = st.file_uploader("CSV, Excel (.xlsx) or PDF statements", type=[s.strip(".") for s in SUPPORTED],
                               accept_multiple_files=True, key=f"ups_{cid}_{len(stmt_files)}")
        if ups and st.button("Add to case", type="primary", key="add_stmts"):
            bad = []
            for f in ups:
                path, added = store.add_file(cid, "statement", f.name, f.getvalue(), user)
                try:
                    parse_statement(path)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{f.name}: {e}")
                    fid = next(x["id"] for x in store.files(cid, "statement") if x["stored_path"] == str(path))
                    store.remove_file(cid, fid, user)
            if bad:
                st.session_state.upload_errors = bad
            st.rerun()
        for msg in st.session_state.pop("upload_errors", []):
            st.error(f"Not added: {msg}")
    with comp_col:
        st.markdown("#### Record a complaint")
        complaint_form()


def render_evidence(case=None):
    """Show what the case holds; add statements and complaints."""
    if case is None:
        add_section()
        st.divider()
    if case is not None:
        rows = []
        for s in case.stmts.values():
            rows.append({"File": Path(s.path).name, "Bank": bank_name(s.bank), "Account": s.account,
                         "Holder": s.holder, "Role": "Victim" if s.account in case.victims else "",
                         "Rows": s.recon["rows"], "Reconciled": "✅" if s.recon["passed"] else "❌",
                         "Closing balance": s.recon["closing_balance"], "SHA-256": s.sha256})
        ev_df = pd.DataFrame(rows)
        ok = int((ev_df.Reconciled == "✅").sum())
        c1, c2, c3 = st.columns(3)
        c1.metric("Statements ingested", len(ev_df))
        c2.metric("Reconciled (opening + credits − debits = balance, every row)", f"{ok}/{len(ev_df)}")
        c3.metric("Cross-bank transfers matched", len(case.res.pairs))
        st.dataframe(ev_df, width="stretch", hide_index=True,
                     column_config={"Closing balance": st.column_config.NumberColumn("Closing balance (₹)",
                                                                                      format="localized"),
                                    "SHA-256": st.column_config.TextColumn(width="large")})
        mcount = case.res.pairs.method.value_counts().to_dict() if len(case.res.pairs) else {}
        st.caption(f"Matching method: {mcount.get('ref', 0)} by full reference number, {mcount.get('ref_suffix', 0)} "
                   f"by reference suffix (bank shows only last digits), {mcount.get('amount_time', 0)} by amount + "
                   f"time. {len(case.res.aliases)} UPI IDs / masked account numbers resolved to real accounts.")
    elif stmt_files:
        st.markdown("#### Statements in this case")
        st.dataframe(pd.DataFrame([{"File": f["filename"], "Uploaded by": f["uploaded_by"], "At": f["uploaded_at"],
                                    "SHA-256": f["sha256"]} for f in stmt_files]), hide_index=True, width="stretch")
    if comp_files:
        st.markdown("#### Complaints")
        crow = []
        for f in comp_files:
            c = json.loads(Path(f["stored_path"]).read_text(encoding="utf-8"))
            found = sum(1 for v in case.seeds.values() if v == c["case_id"]) if case else None
            crow.append({"Complaint": c["case_id"], "NCRP ack no.": c.get("ack_no", "—"),
                         "Victim account": c["victim_account"], "Reported at": c["complaint_ts"],
                         "Fraud payments": len(c["fraud_transactions"]),
                         "Found in statement": "—" if found is None else f"{found}/{len(c['fraud_transactions'])}",
                         "Amount": sum(x["amount"] for x in c["fraud_transactions"])})
        st.dataframe(pd.DataFrame(crow), width="stretch", hide_index=True,
                     column_config={"Amount": st.column_config.NumberColumn("Amount (₹)", format="localized")})
    if stmt_files or comp_files:
        with st.expander("Remove a file from this case"):
            allf = stmt_files + comp_files
            fid = st.selectbox("File", [f["id"] for f in allf],
                               format_func=lambda i: next(f"{f['kind']}: {f['filename']}" for f in allf if f["id"] == i))
            if st.button("Remove", key="rm_file"):
                store.remove_file(cid, fid, user)
                st.rerun()
    if case is not None:
        with st.expander("➕ Add statements (e.g. when banks reply) or record another complaint"):
            add_section()


def complaint_form():
    heads = []
    for f in stmt_files:
        try:
            heads.append({**statement_head(f["stored_path"], f["sha256"]), "path": f["stored_path"], "sha": f["sha256"]})
        except Exception:  # noqa: BLE001
            continue
    pick_tab, json_tab = st.tabs(["Pick payments from the victim's statement", "Upload complaint file (JSON)"])
    with json_tab:
        up = st.file_uploader("Complaint JSON (case_id, victim_account, complaint_ts, fraud_transactions)",
                              type=["json"], key=f"cj_{cid}_{len(comp_files)}")
        if up and st.button("Add complaint file", key="add_cjson"):
            try:
                c = json.loads(up.getvalue())
                assert {"case_id", "victim_account", "complaint_ts", "fraud_transactions"} <= set(c)
                store.add_file(cid, "complaint", up.name, up.getvalue(), user)
                st.rerun()
            except Exception:  # noqa: BLE001
                st.error("That file is not a valid complaint JSON.")
    with pick_tab:
        if not heads:
            st.caption("Upload the victim's bank statement first; then tick the fraudulent payments here.")
            return
        complaint_pick(heads)


def complaint_pick(heads):
    victim = st.selectbox("Victim's account", heads, format_func=lambda h: f"{h['holder']} · {h['account']} · "
                                                                           f"{bank_name(h['bank'])}", key="victim")
    deb = victim_debits(victim["path"], victim["sha"])
    if not len(deb):
        st.caption("This statement has no outgoing payments.")
        return
    with st.form(f"complaint_{cid}", clear_on_submit=True):
        n = len(comp_files) + 1
        c1, c2 = st.columns(2)
        comp_id = c1.text_input("Complaint ID", value=f"CASE-{n:02d}")
        ack = c2.text_input("NCRP acknowledgement no. (14 digits)", max_chars=14)
        d1, d2 = st.columns(2)
        cdate = d1.date_input("Complaint date", value=date.today())
        ctime = d2.time_input("Complaint time", value=time(12, 0), step=timedelta(minutes=5))
        st.caption("Tick the payments the victim reports as fraudulent:")
        ed = deb.copy()
        ed.insert(0, "Fraud", False)
        ed = st.data_editor(ed, hide_index=True, height=220, disabled=["ts", "amount", "ref", "narration"],
                            column_config={"Fraud": st.column_config.CheckboxColumn("Fraud?"),
                                           "ts": st.column_config.DatetimeColumn("When", format="DD MMM HH:mm"),
                                           "amount": st.column_config.NumberColumn("Amount (₹)", format="localized"),
                                           "ref": "Ref no.", "narration": "Narration"}, key=f"ed_{cid}")
        if st.form_submit_button("Save complaint", type="primary"):
            picked = ed[ed.Fraud]
            if not len(picked):
                st.error("Tick at least one fraudulent payment.")
            elif ack and not re.fullmatch(r"\d{14}", ack):
                st.error("The NCRP acknowledgement number must be 14 digits.")
            else:
                comp = {"case_id": comp_id.strip() or f"CASE-{n:02d}", "ack_no": ack or None,
                        "victim_account": victim["account"],
                        "complaint_ts": datetime.combine(cdate, ctime).isoformat(timespec="seconds"),
                        "fraud_transactions": [{"ref": r.ref if isinstance(r.ref, str) else None,
                                                "amount": float(r.amount),
                                                "ts": pd.Timestamp(r.ts).isoformat(timespec="seconds")}
                                               for r in picked.itertuples()]}
                store.add_complaint(cid, comp, user)
                st.rerun()


st.markdown(f"## TH-{cid:04d} · {crec['title']}")
if not stmt_files or not comp_files:
    st.info("**Set up the case:** add the bank statements (victim's and every account the money went to), then "
            "record the complaint by ticking the fraudulent payments in the victim's statement.")
    render_evidence(None)
    st.stop()

key = (cid, tuple(f["stored_path"] for f in stmt_files), tuple(f["stored_path"] for f in comp_files),
       tuple(f["sha256"] for f in stmt_files + comp_files))
try:
    with st.spinner("Parsing, reconciling, matching and scoring…"):
        case = cached_case(*key)
except Exception as e:  # noqa: BLE001
    st.error(f"Could not analyse this case: {e}")
    render_evidence(None)
    st.stop()

if not case.seeds:
    st.error("None of the complaint's fraud payments were found in the victim's statement. Check the victim "
             "account and the payments ticked.")
    render_evidence(case)
    st.stop()

events = case.events
seed_ts = sorted(e.ts for e in events.itertuples() if e.debit_uid in case.seeds)
t_first, t_last = seed_ts[0].to_pydatetime(), events.ts.max().to_pydatetime()
complaint_ts = min(datetime.fromisoformat(c["complaint_ts"]) for c in case.complaints)
golden = min(t_last, max(t_first, complaint_ts + timedelta(minutes=settings.get()["timeline"]["golden_hour_min"])))

with st.sidebar.expander("Analysis settings", expanded=True):
    rule = st.selectbox("Tracing rule", RULES, index=RULES.index("proportional"), format_func=RULE_LABELS.get)
    delay = st.slider("Bank response delay (minutes)", 10, 360, int(settings.get()["plan"]["response_delay_min"]), 10,
                      help="Time from now until the bank actually places the hold.")
    if "as_of" not in st.session_state or not (t_first <= st.session_state.as_of <= t_last):
        st.session_state.as_of = t_last if st.session_state.get("as_of_mode") == "end" else golden
    as_of = st.slider("Situation as of", min_value=t_first, max_value=t_last, step=timedelta(minutes=10),
                      format="DD MMM, HH:mm", key="as_of")
    hrs = (as_of - t_first).total_seconds() / 3600
    st.caption(f"{hrs:.1f} h after the first fraudulent payment · first complaint at {complaint_ts:%d %b %H:%M}")
    b1, b2 = st.columns(2)
    b1.button("Golden hr", width="stretch", key="golden", help="First complaint + 30 min",
              on_click=lambda: st.session_state.update(as_of=golden))
    b2.button("Latest", width="stretch", key="latest", on_click=lambda: st.session_state.update(as_of=t_last))

as_of_iso = None if as_of >= t_last else as_of.isoformat()
try:
    plan = cached_plan(key, as_of_iso, rule, delay)
except Exception as e:  # noqa: BLE001
    st.error(f"Planning failed: {e}")
    st.stop()

sm = plan.summary
st.sidebar.divider()
st.sidebar.markdown(f"**Complaints:** {', '.join(c['case_id'] for c in case.complaints)}  \n"
                    f"**Statements:** {len(case.stmts)} · **Banks:** {len({s.bank for s in case.stmts.values()})}")

# ------------------------------------------------------------------ header + KPIs
st.warning("SYNTHETIC DATA · PROTOTYPE · notices are drafts for the Investigating Officer, not legal advice.", icon="⚠️")
st.markdown(f"### Situation at {as_of:%d %b %Y, %H:%M} · rule: {RULE_LABELS[rule].split(' —')[0]}")
k = st.columns(6)
k[0].metric("Victim money moved", rupee(sm["victim_loss_total"]))
k[1].metric("Holdable now", rupee(sm["holdable_now"]), f"{sm['accounts_to_lien']} accounts", delta_color="off", delta_arrow="off")
k[2].metric(f"Expected after {delay} min", rupee(sm["expected_recoverable_after_delay"]))
k[3].metric("Cashed out", rupee(sm["cashed_out"]))
k[4].metric("Moved beyond our data", rupee(sm["left_to_unknown_accounts"]), f"{sm['next_requests']} to request",
            delta_color="off", delta_arrow="off")
k[5].metric("Conservation check", "✅ balanced" if abs(sm["conservation_gap"]) < 1 else "❌ gap",
            f"gap ₹{sm['conservation_gap']:,.2f}", delta_color="off", delta_arrow="off")

tabs = st.tabs(["📥 Case & evidence", "🕸️ Money trail", "🧑‍💻 Mule risk", "🛑 Hold plan", "⏱️ Delay cost",
                "📨 Next requests & documents", "🧾 Audit log"])

# ------------------------------------------------------------------ 1 · case & evidence
with tabs[0]:
    render_evidence(case)

# ------------------------------------------------------------------ 2 · money trail
def trail_html(plan, det, victims, stmts, height=640) -> str:
    from pyvis.network import Network
    sel = plan.results[plan.rule]
    D = det.set_index("account")
    agg, per_case = {}, {}

    def norm(n):
        n = str(n)
        return "SINK:" + n.split(":")[1] if n.startswith("SINK:") else n
    for ts, s, d, case_id, amt in sel.edges:
        k2 = (norm(s), norm(d))
        agg[k2] = agg.get(k2, 0) + amt
    level = {v: 0 for v in victims}
    for _ in range(12):
        for (s, d) in agg:
            if s in level and not d.startswith("SINK:"):
                level[d] = min(level.get(d, 99), level[s] + 1)
    maxl = max(level.values()) if level else 1
    nodes = {x for e in agg for x in e}
    held = {a: c for a, c in sel.holdings.items()}
    net = Network(height=f"{height}px", width="100%", directed=True, bgcolor="#fcfcfb", font_color="#0b0b0b",
                  cdn_resources="in_line")
    for n in nodes:
        lvl = maxl + 1 if n.startswith("SINK:") else level.get(n, maxl)
        h = sum(held.get(n, {}).values())
        if n in victims:
            color, label, kind = "#2a78d6", "Victim\n…" + n[-4:], "Victim"
        elif n.startswith("SINK:"):
            color, label, kind = "#3a3936", n.split(":")[1], "Cash-out"
        elif n in D.index and D.loc[n].business_guard:
            color, label, kind = "#7d7c76", f"{str(D.loc[n].holder).title()[:18]}\n…{n[-4:]}", "Protected business"
        elif n in D.index:
            color, label, kind = RISK_COLOR.get(D.loc[n].risk, "#b9b8b2"), "…" + n[-4:], f"{D.loc[n].risk} risk"
        else:
            color, label, kind = {"background": "#ffffff", "border": "#52514e"}, n.split(":", 1)[-1][:22], "Not in our data"
        title = [f"{kind}: {n}"]
        if n in stmts:
            title.append(f"Holder: {stmts[n].holder} ({bank_name(stmts[n].bank)})")
        if h:
            title.append(f"Victim money held now: ₹{h:,.0f}")
            title += [f"  {c}: ₹{v:,.0f}" for c, v in held[n].items()]
        if n in D.index and kind not in ("Victim",):
            title.append(f"Score {int(D.loc[n].score)}: {D.loc[n].reasons}")
        net.add_node(n, label=label, title="\n".join(title), color=color, level=lvl,
                     size=12 + min(40, h / 4000), shape="dot", borderWidth=2)
    mx = max(agg.values()) if agg else 1
    for (s, d), amt in agg.items():
        net.add_edge(s, d, title=f"₹{amt:,.0f} of victim money", color="#9a9993",
                     width=1 + 9 * amt / mx, arrows="to")
    net.set_options(json.dumps({
        "layout": {"hierarchical": {"enabled": True, "direction": "LR", "sortMethod": "directed",
                                    "levelSeparation": 230, "nodeSpacing": 85}},
        "physics": {"enabled": False},
        "edges": {"smooth": {"type": "cubicBezier", "forceDirection": "horizontal", "roundness": 0.4}},
        "nodes": {"font": {"size": 13, "multi": False}},
        "interaction": {"hover": True, "tooltipDelay": 80, "navigationButtons": True}}))
    html = net.generate_html(notebook=False)
    return html.replace("network = new vis.Network(container, data, options);",
                        "network = new vis.Network(container, data, options);\n"
                        "network.once('afterDrawing', function () { network.fit({animation: false}); });")


with tabs[1]:
    st.caption("Victim money only, traced under the selected rule up to the chosen time. Hover any node for details; "
               "drag to pan, scroll to zoom. Move **Situation as of** in the sidebar to replay the case.")
    lg = st.columns(7)
    for col, (lab, c) in zip(lg, [("Victim", "#2a78d6"), ("High-risk mule", "#d03b3b"), ("Medium risk", "#ec835a"),
                                  ("Protected business", "#7d7c76"), ("Low risk", "#b9b8b2"),
                                  ("Not in our data", "#ffffff"), ("Cash-out", "#3a3936")]):
        col.markdown(f"<span style='display:inline-block;width:12px;height:12px;border-radius:6px;background:{c};"
                     f"border:1.5px solid #52514e;margin-right:6px'></span>{lab}", unsafe_allow_html=True)
    if plan.results[rule].edges:
        components.html(trail_html(plan, case.det, case.victims, case.stmts), height=660)
    else:
        st.info("No victim money has moved yet at this time.")
    sel = plan.results[rule]
    band = plan.liens[["account", "holder", "hold_amount", "band_min", "band_max"]] if len(plan.liens) else pd.DataFrame()
    if len(band):
        with st.expander("How much is in each account under each tracing rule?"):
            byrule = pd.DataFrame([{"account": a, **{r: round(sum(plan.results[r].holdings.get(a, {}).values()), 2)
                                                     for r in RULES}} for a in band.account])
            st.dataframe(band.merge(byrule, on="account"), width="stretch", hide_index=True)
            st.caption("Hold amount uses the selected rule. Band = min–max across all four rules. A ₹0 minimum means "
                       "the hold is contestable; route it through a Magistrate's order (s.107 BNSS).")

# ------------------------------------------------------------------ 3 · mule risk
with tabs[2]:
    det = case.det.copy()
    det["status"] = det.apply(lambda r: "Protected business" if r.business_guard else r.risk, axis=1)
    pick = st.multiselect("Show", ["HIGH", "MEDIUM", "LOW", "Protected business"],
                          default=["HIGH", "MEDIUM", "Protected business"])
    view = det[det.status.isin(pick)].sort_values("score", ascending=False)
    st.dataframe(view[["account", "holder", "status", "score", "reasons", "total_in", "pass_through",
                       "median_dwell_min", "account_age_days"]],
                 width="stretch", hide_index=True,
                 column_config={"reasons": st.column_config.TextColumn("Why flagged", width="large"),
                                "total_in": st.column_config.NumberColumn("Total in (₹)", format="localized"),
                                "pass_through": st.column_config.NumberColumn("Out ÷ in", format="%.2f"),
                                "median_dwell_min": st.column_config.NumberColumn("Median dwell (min)", format="%.0f"),
                                "account_age_days": "Age (days)"})
    acct = st.selectbox("Open an account's statement", view.account.tolist() or ["—"])
    if acct in case.stmts:
        tx = case.txns[case.txns.account == acct][["ts", "direction", "amount", "balance", "mode", "narration"]]
        st.dataframe(tx, width="stretch", hide_index=True, height=300)
    _T = settings.get()["detect"]
    st.caption(f"Score: account age, pass-through, dwell time, fan-in/out, structuring under ₹{_T['structuring_high']:,}, "
               f"cash-out share, time-ordered loops. Score ≥{_T['high_score']} = HIGH. Businesses with many long-standing "
               "customers and nodal/pool accounts are protected: amount-only holds, never freezes. "
               "Every threshold and its reason: docs/SETTINGS.md.")

# ------------------------------------------------------------------ 4 · hold plan
with tabs[3]:
    if not len(plan.liens):
        st.info("No victim money is held in any analysed account at this time.")
    else:
        top = plan.liens.iloc[0]
        st.success(f"**Priority 1:** lien ₹{top.hold_amount:,.0f} in {top.holder} ({top.account}, "
                   f"{bank_name(top.bank)}). P(still there after {delay} min) = {top.p_still_there:.0%}. "
                   f"This one hold covers {top.cumulative_share:.0%} of the expected recovery.")
        lv = plan.liens.copy()
        lv["bank"] = lv.bank.map(lambda b: bank_name(b, b))
        lv["range"] = lv.apply(lambda r: f"₹{r.band_min:,.0f} – ₹{r.band_max:,.0f}", axis=1)
        lv["who"] = lv.apply(lambda r: "Protected business" if r.business_guard else f"{r.risk} risk", axis=1)
        lv["do"] = lv.apply(lambda r: "Amount-only lien, do NOT freeze" if r.business_guard
                            else ("Lien, via Magistrate (contestable)" if r.band_min < 1 else "Lien on traced amount"),
                            axis=1)
        st.dataframe(lv[["priority", "holder", "bank", "hold_amount", "range", "p_still_there", "do"]],
                     width="stretch", hide_index=True,
                     column_config={
                         "priority": st.column_config.NumberColumn("#", width="small"),
                         "holder": "Account holder",
                         "bank": "Bank",
                         "hold_amount": st.column_config.NumberColumn("Hold (₹)", format="localized"),
                         "range": "Range across rules",
                         "p_still_there": st.column_config.ProgressColumn("Chance still there", min_value=0,
                                                                          max_value=1, format="%.2f"),
                         "do": "Action"})
        with st.expander("Details: account numbers, risk, layer, expected recovery, full action text"):
            st.dataframe(lv[["priority", "account", "holder", "who", "layer", "balance_now", "expected_recoverable",
                             "cumulative_share", "action", "reasons"]],
                         width="stretch", hide_index=True,
                         column_config={"who": "Status", "balance_now": st.column_config.NumberColumn(
                             "Balance now (₹)", format="localized"),
                             "expected_recoverable": st.column_config.NumberColumn("Expected (₹)", format="localized"),
                             "cumulative_share": st.column_config.ProgressColumn("Cumulative share", min_value=0,
                                                                                 max_value=1, format="%.2f"),
                             "action": st.column_config.TextColumn("Action", width="large"),
                             "reasons": st.column_config.TextColumn("Why flagged", width="large")})
    c1, c2 = st.columns([1, 1])
    with c1:
        st.markdown("#### Fewest accounts to block every route")
        cut = plan.cut
        if cut.get("accounts"):
            holders = len(plan.liens) - int(plan.liens.business_guard.sum())
            st.markdown(f"Holding these **{len(cut['accounts'])} account(s)** blocks every route seen so far from the "
                        f"{holders} accounts holding victim money to cash-out or beyond our data.")
            names = {a: (case.stmts[a].holder if a in case.stmts else "Not in our data yet") for a in cut["accounts"]}
            st.dataframe(pd.DataFrame([{"Account": d["account"], "Holder": names[d["account"]],
                                        "Risk": d["risk"].title(),
                                        "Holds victim money now": "Yes" if d["holds_money_now"] else "No"}
                                       for d in cut["detail"]]), width="stretch", hide_index=True)
            _P = settings.get()["plan"]
            st.caption(f"Worked out as a minimum cut: each account costs {_P['cost_high_risk']:g} if high-risk, "
                       f"{_P['cost_medium_risk']:g} if medium, {_P['cost_unknown_external']:g} if unknown, "
                       f"{_P['cost_low_risk']:g} if low-risk and {_P['cost_guarded']:g} if it is a protected business, "
                       "so innocent businesses are never picked.")
        else:
            st.info(cut.get("note", "No cut needed."))
    with c2:
        st.markdown("#### Prospective holds (money already passed through)")
        if len(plan.prospective):
            st.dataframe(plan.prospective[["holder", "layer", "victim_money_received", "shortfall", "note"]],
                         width="stretch", hide_index=True,
                         column_config={"holder": "Account holder",
                                        "victim_money_received": st.column_config.NumberColumn("Received (₹)",
                                                                                               format="localized"),
                                        "shortfall": st.column_config.NumberColumn("Shortfall (₹)", format="localized"),
                                        "note": st.column_config.TextColumn("Note", width="large")})
        else:
            st.info("None.")
    st.markdown("#### Split between victims")
    st.dataframe(plan.apportionment, width="stretch", hide_index=True,
                 column_config={"case_id": "Complaint",
                                "victim_loss": st.column_config.NumberColumn("Victim loss (₹)", format="localized"),
                                "traced_and_holdable": st.column_config.NumberColumn("Traced & holdable (₹)",
                                                                                     format="localized"),
                                "share_of_loss": st.column_config.ProgressColumn("Share of loss", min_value=0,
                                                                                 max_value=1, format="%.2f")})

# ------------------------------------------------------------------ 5 · delay cost
with tabs[4]:
    meta = case_meta(case)
    cv = plan.curve.copy()
    cv["loss"] = cv.case_id.map({k: v["total"] for k, v in meta.items()})
    cv["recoverable_pct"] = (100 * (cv.loss - cv.cashed_out - cv.left_to_unknown_accounts) / cv.loss).round(1)
    cv["recoverable_rs"] = (cv.loss - cv.cashed_out - cv.left_to_unknown_accounts).round(0)
    cases = sorted(cv.case_id.unique())
    color = alt.Scale(domain=cases, range=SERIES[:len(cases)])
    base = alt.Chart(cv).encode(
        x=alt.X("hours_after_first_fraud:Q", title="Hours after the first fraudulent payment (when holds land)"),
        y=alt.Y("recoverable_pct:Q", title="% of loss still recoverable", scale=alt.Scale(domain=[0, 100])),
        color=alt.Color("case_id:N", scale=color, legend=alt.Legend(title=None, orient="top")))
    lines = base.mark_line(strokeWidth=2.5, interpolate="step-after")
    hover = alt.selection_point(fields=["hours_after_first_fraud"], nearest=True, on="pointerover", empty=False)
    pts = base.mark_point(size=60, filled=True).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("case_id:N", title="Case"), alt.Tooltip("hours_after_first_fraud:Q", title="Hours"),
                 alt.Tooltip("recoverable_pct:Q", title="% recoverable"),
                 alt.Tooltip("recoverable_rs:Q", title="₹ recoverable", format=",.0f")]).add_params(hover)
    rule_line = alt.Chart(cv).mark_rule(color="#c3c2b7").encode(x="hours_after_first_fraud:Q").transform_filter(hover)
    ends = cv.sort_values("hours_after_first_fraud").groupby("case_id").tail(1).sort_values("recoverable_pct").copy()
    ly = []
    for v in ends.recoverable_pct:
        ly.append(max(v, ly[-1] + 6) if ly else v)
    ends["ly"] = ly
    labels = alt.Chart(ends).mark_text(align="left", dx=6, fontSize=12, color="#0b0b0b").encode(
        x="hours_after_first_fraud:Q", y="ly:Q",
        text=alt.Text("label:N")).transform_calculate(label="datum.case_id + '  ' + format(datum.recoverable_pct, '.0f') + '%'")
    comp = pd.DataFrame([{"case_id": c, "h": meta[c]["complaint_hours"]} for c in cases if c in meta])
    comp = comp.merge(cv, on="case_id")
    comp["d"] = (comp.hours_after_first_fraud - comp.h).abs()
    comp = comp.loc[comp.groupby("case_id").d.idxmin()]
    cmarks = alt.Chart(comp).mark_point(shape="diamond", size=140, filled=True, stroke="#fcfcfb").encode(
        x="hours_after_first_fraud:Q", y="recoverable_pct:Q", color=alt.Color("case_id:N", scale=color, legend=None),
        tooltip=[alt.Tooltip("case_id:N", title="Complaint registered"),
                 alt.Tooltip("hours_after_first_fraud:Q", title="Hours after fraud")])
    if len(cases) <= 8:
        chart = lines + rule_line + pts + labels + cmarks
    else:
        # Many complaints: individual lines become a faint background and one loss-weighted line shows the
        # whole case: if every complaint were acted on h hours after its own first payment, what share is saved.
        wide = cv.pivot_table(index="hours_after_first_fraud", columns="case_id", values="recoverable_rs").sort_index().ffill()
        loss = cv.groupby("case_id").loss.first()
        agg = pd.DataFrame({"hours_after_first_fraud": wide.index,
                            "recoverable_pct": (100 * wide.sum(axis=1) / loss[wide.columns].sum()).round(1).values})
        faint = base.mark_line(strokeWidth=1, opacity=0.25, interpolate="step-after").encode(
            color=alt.Color("case_id:N", scale=color, legend=None))
        total = alt.Chart(agg).mark_line(strokeWidth=4, color="#0b0b0b", interpolate="step-after").encode(
            x="hours_after_first_fraud:Q", y="recoverable_pct:Q",
            tooltip=[alt.Tooltip("hours_after_first_fraud:Q", title="Hours"),
                     alt.Tooltip("recoverable_pct:Q", title="% of all victims' loss recoverable")])
        end = agg.tail(1).assign(label=lambda d: "All complaints  " + d.recoverable_pct.round(0).astype(int).astype(str) + "%")
        tl = alt.Chart(end).mark_text(align="left", dx=6, fontSize=13, fontWeight="bold").encode(
            x="hours_after_first_fraud:Q", y="recoverable_pct:Q", text="label:N")
        chart = faint + total + tl + cmarks
        st.caption(f"{len(cases)} complaints: thin lines are single complaints, the bold line is all victims' "
                   "money together, as if each complaint were acted on that many hours after its first payment.")
    st.altair_chart(chart.properties(height=420), width="stretch")
    st.caption("◆ = complaint registered. Recoverable = not yet cashed out and not yet moved beyond the analysed "
               "statements. Hover for exact values.")
    summ = []
    for c in cases:
        g = cv[cv.case_id == c]
        row = {"Case": c}
        for h in (1, 3, 6, 12, 24):
            v = g.loc[(g.hours_after_first_fraud - h).abs().idxmin(), "recoverable_pct"]
            row[f"{h} h"] = f"{v:.0f}%"
        summ.append(row)
    st.dataframe(pd.DataFrame(summ), hide_index=True)

# ------------------------------------------------------------------ 6 · next requests & documents
with tabs[5]:
    st.markdown("#### Where the trail leaves our data → statements to request next (s.94 BNSS)")
    if len(plan.next_requests):
        nr = plan.next_requests.copy()
        nr["bank"] = nr.bank.map(lambda b: bank_name(b, "to identify"))
        st.dataframe(nr[["identifier", "name_seen", "bank", "victim_money_sent", "first_seen", "from_accounts"]],
                     width="stretch", hide_index=True,
                     column_config={"victim_money_sent": st.column_config.NumberColumn("Victim money sent (₹)", format="localized")})
    else:
        st.success("The trail is closed: every rupee is either held in an analysed account or cashed out.")
    names = {f["filename"] for f in stmt_files}
    b2_names = {p.name for p in (DATA / "statements" / "ring1_batch2").glob("*")}
    if crec["is_demo"] and b2_names and not b2_names <= names:
        if st.button("📥 Demo: requested statements arrive (batch 2 + CASE-03)", type="primary", key="load_b2"):
            with st.spinner("Adding the requested statements…"):
                store.add_demo_batch2(cid, user, DATA)
            open_case(cid, as_of_mode="end")
            st.rerun()
    st.caption("Real case: when the banks reply, add their statements in **Case & evidence**; the trail extends "
               "automatically.")
    st.divider()
    st.markdown("#### Documents")
    if st.button("🧾 Generate case report, notices and evidence pack", key="gen"):
        from tracehold.report import write_all
        with st.spinner("Writing PDF report, charts and draft notices…"):
            out = store.case_dir(cid) / "reports" / f"report_{datetime.now():%Y%m%d_%H%M%S}"
            ev = DATA / "eval.json"
            metrics = json.loads(ev.read_text(encoding="utf-8")) if ev.exists() else None
            write_all(plan, case.det, case.stmts, case.audit, out, case_meta(case), metrics)
            case.audit.append("REPORT", {"dir": out.name}, "investigator")
            st.session_state.report_dir = str(out)
    if st.session_state.get("report_dir"):
        out = Path(st.session_state.report_dir)
        d1, d2, d3 = st.columns(3)
        d1.download_button("⬇ Case report (PDF)", (out / "case_report.pdf").read_bytes(), "case_report.pdf",
                           "application/pdf", width="stretch")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for f in (out / "notices").glob("*.md"):
                z.write(f, f.name)
        d2.download_button("⬇ Draft notices (zip)", buf.getvalue(), "notices.zip", "application/zip", width="stretch")
        d3.download_button("⬇ Hold plan (CSV)", (out / "hold_plan.csv").read_bytes(), "hold_plan.csv", "text/csv",
                           width="stretch")
        with st.expander("Preview draft notices"):
            for f in sorted((out / "notices").glob("*.md")):
                st.markdown(f"**{f.name}**")
                st.markdown(f.read_text(encoding="utf-8"))

# ------------------------------------------------------------------ 7 · audit
with tabs[6]:
    okc, n = case.audit.verify()
    (st.success if okc else st.error)(f"Hash chain {'INTACT' if okc else 'BROKEN'} · {n} entries. Each entry stores "
                                      "the SHA-256 of the previous one, so any edit to history is detectable.")
    ents = pd.DataFrame(case.audit.entries())
    if len(ents):
        ents["details"] = ents.details.map(lambda d: json.dumps(d, default=str))
        st.dataframe(ents[["ts", "actor", "action", "details", "entry_hash"]], width="stretch", hide_index=True)
