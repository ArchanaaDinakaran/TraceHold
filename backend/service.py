"""Bridge between the API and the tracing engine.

A case's analysis depends only on its inputs: the active statement files (by SHA-256), the active
complaints, the officers' link decisions and the saved statement formats. That set of inputs is a
"case version". Each version is analysed once, cached, and logged once in the audit trail
(ANALYSE), so viewing a case many times does not flood the log or recompute everything.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
from fastapi import HTTPException
from sqlalchemy import select

from tracehold import settings
from tracehold.banks import bank_name
from tracehold.pipeline import NullAudit, detect_as_of, load_case
from tracehold.plan import make_plan
from tracehold.trace import RULES

from .audit import CaseAudit
from .config import get_settings
from .db import Case, LinkDecision, SessionLocal, StatementFormat


class AnalysisError(Exception):
    """The case exists but is not ready for this view (missing files, no fraud payments found...)."""


# ------------------------------------------------------------------ helpers
def case_dir(case_id: int):
    d = get_settings().storage_dir / "cases" / str(int(case_id))
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean(o):
    """Make engine output JSON-safe: timestamps -> ISO text, numpy -> Python, NaN/inf -> null."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [clean(v) for v in o]
    if isinstance(o, pd.Timestamp):
        return None if pd.isna(o) else o.isoformat()
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return None if (math.isnan(o) or math.isinf(o)) else float(o)
    if o is pd.NA or o is pd.NaT:
        return None
    return o


def records(df) -> list[dict]:
    if df is None or not len(df):
        return []
    return clean(df.to_dict("records"))


def decisions_for(db, case_id: int) -> dict:
    out = {"confirmed": set(), "rejected": set()}
    for d in db.scalars(select(LinkDecision).where(LinkDecision.case_id == case_id)):
        out[d.decision].add((d.debit_uid, d.credit_uid))
    return out


def formats_all(db) -> list[dict]:
    return [f.as_engine_dict() for f in db.scalars(select(StatementFormat).order_by(StatementFormat.id))]


# ------------------------------------------------------------------ analysis (cached per case version)
_lock = threading.Lock()
_cases: OrderedDict = OrderedDict()
_plans: OrderedDict = OrderedDict()
MAX_CASES, MAX_PLANS = 8, 64


def _put(cache: OrderedDict, key, value, limit: int):
    with _lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)


def _get(cache: OrderedDict, key):
    with _lock:
        v = cache.get(key)
        if v is not None:
            cache.move_to_end(key)
        return v


def case_version(case: Case, decisions: dict, formats: list[dict]) -> str:
    sig = {"files": sorted(f.sha256 for f in case.active_files),
           "complaints": sorted(json.dumps(c.as_engine_dict(), sort_keys=True) for c in case.active_complaints),
           "decisions": {k: sorted(map(list, v)) for k, v in decisions.items()},
           "formats": formats}
    return hashlib.sha256(json.dumps(sig, sort_keys=True, default=str).encode()).hexdigest()[:16]


def analysis(case: Case):
    files, comps = case.active_files, case.active_complaints
    if not files:
        raise AnalysisError("No bank statements in this case yet.")
    if not comps:
        raise AnalysisError("No complaint in this case yet.")
    with SessionLocal() as db:
        decisions, formats = decisions_for(db, case.id), formats_all(db)
    version = case_version(case, decisions, formats)
    ec = _get(_cases, (case.id, version))
    if ec is not None:
        return ec
    try:
        ec = load_case([], None, statement_paths=[f.stored_path for f in files],
                       complaints=[c.as_engine_dict() for c in comps], audit=NullAudit(),
                       decisions=decisions, formats=formats)
    except (ValueError, KeyError) as e:
        raise AnalysisError(f"Could not analyse this case: {e}") from e
    if not ec.seeds:
        raise AnalysisError("None of the complaint's fraud payments were found in the victim's statement. "
                            "Check the victim account and the payments recorded in the complaint.")
    ec.version = version
    ec.audit = CaseAudit(case.id)
    pairs = ec.res.pairs
    ec.audit.append("ANALYSE", {
        "version": version, "statements": len(ec.stmts), "complaints": len(ec.complaints),
        "reconciliation_failed": [s.account for s in ec.stmts.values() if not s.recon["passed"]],
        "links": int(len(pairs)), "links_needing_review": int(pairs.needs_review.sum()) if len(pairs) else 0,
        "officer_decisions": {k: len(v) for k, v in decisions.items()},
        "reversals_netted": len(ec.reversals or []), "fraud_payments_matched": len(ec.seeds)}, "system")
    _put(_cases, (case.id, version), ec, MAX_CASES)
    return ec


def timeline(ec) -> dict:
    seed_ts = sorted(e.ts for e in ec.events.itertuples() if e.debit_uid in ec.seeds)
    t_first, t_last = seed_ts[0].to_pydatetime(), ec.events.ts.max().to_pydatetime()
    complaint_ts = min(datetime.fromisoformat(c["complaint_ts"]) for c in ec.complaints)
    golden = min(t_last, max(t_first, complaint_ts + timedelta(minutes=settings.get()["timeline"]["golden_hour_min"])))
    return {"first_fraud": t_first, "last_event": t_last, "golden_hour": golden, "first_complaint": complaint_ts,
            "complaints": [{"complaint_id": c["case_id"], "complaint_ts": c["complaint_ts"],
                            "first_fraud": min(f["ts"] for f in c["fraud_transactions"])} for c in ec.complaints]}


def resolve_as_of(ec, as_of: str) -> datetime | None:
    if as_of in (None, "", "latest"):
        return None
    if as_of == "golden":
        t = timeline(ec)
        return None if t["golden_hour"] >= t["last_event"] else t["golden_hour"]
    try:
        return datetime.fromisoformat(as_of).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(400, "as_of must be 'latest', 'golden' or an ISO date-time.")


def plan(case: Case, as_of: str, rule: str, delay: int, username: str):
    if rule not in RULES:
        raise HTTPException(400, f"rule must be one of {', '.join(RULES)}.")
    ec = analysis(case)
    t = resolve_as_of(ec, as_of)
    key = (case.id, ec.version, t, rule, int(delay))
    p = _get(_plans, key)
    if p is None:
        p = make_plan(ec.events, ec.stmts, ec.seeds, ec.victims, detect_as_of(ec, t), ec.res, as_of=t, rule=rule,
                      response_delay_min=delay)
        _put(_plans, key, p, MAX_PLANS)
    return ec, p, t


# ------------------------------------------------------------------ views
def evidence(ec) -> dict:
    pairs = ec.res.pairs
    stmts = [{"file": s.path.replace("\\", "/").rsplit("/", 1)[-1], "bank": s.bank, "bank_name": bank_name(s.bank),
              "account": s.account, "holder": s.holder, "ifsc": s.ifsc, "layout": s.fmt, "rows": s.recon["rows"],
              "reconciled": s.recon["passed"], "row_mismatches": s.recon["row_mismatches"][:20],
              "date_only": s.date_only, "opening_balance": s.opening_balance,
              "closing_balance": s.recon["closing_balance"], "sha256": s.sha256}
             for s in ec.stmts.values()]
    seeded = {}
    for uid, cid in ec.seeds.items():
        seeded[cid] = seeded.get(cid, 0) + 1
    return clean({
        "version": ec.version, "statements": stmts,
        "links": {"total": int(len(pairs)),
                  "by_method": pairs.method.value_counts().to_dict() if len(pairs) else {},
                  "needing_review": int(pairs.needs_review.sum()) if len(pairs) else 0},
        "aliases_resolved": len(ec.res.aliases),
        "reversals_netted": ec.reversals or [],
        "complaints": [{"complaint_id": c["case_id"], "victim_account": c["victim_account"],
                        "fraud_payments": len(c["fraud_transactions"]),
                        "matched_in_statement": seeded.get(c["case_id"], 0)} for c in ec.complaints]})


def plan_view(ec, p, t) -> dict:
    liens = p.liens.copy()
    if len(liens):
        liens.insert(2, "bank_name", liens.bank.map(bank_name))
    nr = p.next_requests.copy()
    if len(nr):
        nr.insert(3, "bank_name", nr.bank.map(lambda b: bank_name(b, "Bank to be identified")))
    pairs = ec.res.pairs
    return clean({"version": ec.version, "as_of": t or "latest", "rule": p.rule, "summary": p.summary,
                  "liens": records(liens), "prospective": records(p.prospective), "cut": p.cut,
                  "next_requests": records(nr), "apportionment": records(p.apportionment),
                  "links_needing_review": int(pairs.needs_review.sum()) if len(pairs) else 0})


def graph(ec, p) -> dict:
    """Victim-money flow under the plan's rule: aggregated edges and typed nodes with hop levels."""
    sel = p.results[p.rule]
    D = ec.det.set_index("account")
    agg: dict = {}
    for ts, s, d, case_id, amt in sel.edges:
        k = (str(s), str(d))
        e = agg.setdefault(k, {"amount": 0.0, "per_case": {}, "first": ts})
        e["amount"] += amt
        e["per_case"][case_id] = e["per_case"].get(case_id, 0) + amt
        e["first"] = min(e["first"], ts)
    level = {v: 0 for v in ec.victims}
    for _ in range(12):
        for (s, d) in agg:
            if s in level and not d.startswith("SINK:"):
                level[d] = min(level.get(d, 99), level[s] + 1)
    nodes = []
    for n in sorted({x for k in agg for x in k}):
        held = sel.holdings.get(n, {})
        if n in ec.victims:
            kind = "victim"
        elif n.startswith("SINK:"):
            kind = "cash_out"
        elif n in D.index:
            kind = "protected_business" if D.loc[n].business_guard else f"risk_{D.loc[n].risk.lower()}"
        else:
            kind = "outside_our_data"
        st = ec.stmts.get(n)
        nodes.append({"id": n, "kind": kind, "level": level.get(n), "holder": st.holder if st else None,
                      "bank": bank_name(st.bank) if st else None, "held_now": round(sum(held.values()), 2),
                      "held_per_case": held, "score": int(D.loc[n].score) if n in D.index else None,
                      "reasons": D.loc[n].reasons if n in D.index else None})
    edges = [{"source": s, "target": d, "amount": round(v["amount"], 2), "first_ts": v["first"],
              "per_case": {k: round(x, 2) for k, x in v["per_case"].items()}} for (s, d), v in agg.items()]
    return clean({"nodes": nodes, "edges": edges})


def delay_curves(ec, p) -> dict:
    if not len(p.curve):
        return {}
    out = {}
    cols = ["hours_after_first_fraud", "recoverable_share", "held_in_known_accounts", "cashed_out",
            "left_to_unknown_accounts", "victim_money_moved"]
    for cid, g in p.curve.groupby("case_id"):
        out[cid] = records(g[cols])
    return out


def detections(ec) -> list[dict]:
    return records(ec.det.sort_values("score", ascending=False))


def statement_rows(ec, account: str) -> dict:
    st = ec.stmts[account]
    reversed_uids = {r["debit_uid"] for r in ec.reversals or []} | {r["credit_uid"] for r in ec.reversals or []}
    cols = [c for c in ("row_no", "ts", "direction", "amount", "balance", "mode", "narration", "ref", "cp_vpa",
                        "cp_acct", "cp_acct_last4", "cp_ifsc", "date_only") if c in st.rows]
    rows = st.rows[cols].copy()
    rows["reversed"] = [f"{account}:{r}" in reversed_uids for r in rows.row_no]
    return {"account": account, "holder": st.holder, "bank": bank_name(st.bank), "rows": records(rows)}


def links(ec, case_id: int, only_review: bool = False) -> dict:
    """Cross-bank links with the evidence behind each, for officer review."""
    rows = ec.txns.set_index("uid")
    with SessionLocal() as db:
        decided = {(d.debit_uid, d.credit_uid): d for d in
                   db.scalars(select(LinkDecision).where(LinkDecision.case_id == case_id))}

    def side(uid):
        if uid not in rows.index:
            return {"uid": uid}
        r = rows.loc[uid]
        return {"uid": uid, "account": r.account, "bank": bank_name(r.bank), "ts": r.ts, "amount": r.amount,
                "ref": r.ref, "narration": r.narration, "date_only": bool(r.get("date_only", False))}

    out = []
    for p in ec.res.pairs.itertuples() if len(ec.res.pairs) else []:
        if only_review and not p.needs_review:
            continue
        d = decided.get((p.debit_uid, p.credit_uid))
        why = {"ref": "same reference number on both sides", "ref_suffix": "references match (one bank prints "
               "only the last digits)", "amount_time": "same amount, close in time; no reference to compare",
               "officer_confirmed": "confirmed by an officer"}[p.method]
        out.append({"debit": side(p.debit_uid), "credit": side(p.credit_uid), "amount": p.amount,
                    "confidence": p.confidence, "method": p.method, "why": why, "ambiguous": bool(p.ambiguous),
                    "needs_review": bool(p.needs_review),
                    "decision": d.decision if d else None, "decided_by": d.decided_by if d else None})
    rejected = [{"debit": side(k[0]), "credit": side(k[1]), "decided_by": d.decided_by, "note": d.note}
                for k, d in decided.items() if d.decision == "rejected"]
    return clean({"version": ec.version, "links": out, "rejected": rejected})
