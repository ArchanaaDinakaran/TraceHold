"""End-to-end case pipeline: statements + complaints -> plan + report."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from .detect import detect
from .ingest import AuditLog, load_statements, statement_files
from .plan import make_plan
from .resolve import Resolution, find_reversals, find_seeds, resolve
from .trace import build_events


@dataclass
class Case:
    stmts: dict
    txns: object
    res: object
    events: object
    seeds: dict
    victims: set
    complaints: list
    det: object
    audit: AuditLog
    reversals: list = None


class NullAudit:
    """For callers that log analysis themselves (the API logs one entry per analysed case version)."""
    def append(self, *a, **k):
        return {}

    def verify(self):
        return True, 0

    def entries(self):
        return []


def load_case(statement_dirs, complaint_files, audit_path=None, actor="demo-IO", statement_paths=None,
              log_ingest=True, complaints: list[dict] | None = None, audit=None, decisions: dict | None = None,
              formats: list[dict] | None = None) -> Case:
    """statement_dirs: folders of statements (or pass statement_paths: explicit files).
    complaint_files: complaint JSON files (or pass `complaints`: the parsed dicts).
    audit: an object with append/verify/entries (default: a hash-chained file at audit_path).
    decisions: officer decisions on cross-bank links ({"confirmed": {...}, "rejected": {...}}).
    formats: saved column mappings for real bank layouts.
    log_ingest=False when uploads were already logged (saved cases log UPLOAD once, at upload time)."""
    audit = audit if audit is not None else AuditLog(audit_path)
    paths = list(statement_paths) if statement_paths is not None else statement_files(*statement_dirs)
    if not paths:
        raise ValueError("No bank statements in this case yet.")
    stmts, txns = load_statements(paths, audit if log_ingest else None, actor, formats)
    if not log_ingest:
        bad = [s.account for s in stmts.values() if not s.recon["passed"]]
        audit.append("ANALYSE", {"statements": len(stmts), "reconciliation_failed": bad}, actor)
    reversals = find_reversals(txns)
    if reversals:
        drop = {r["debit_uid"] for r in reversals} | {r["credit_uid"] for r in reversals}
        txns = txns[~txns.uid.isin(drop)].reset_index(drop=True)
        audit.append("REVERSALS", {"netted": len(reversals)}, actor)
    res = resolve(txns, decisions)
    audit.append("RESOLVE", {"pairs": int(len(res.pairs)), "aliases": len(res.aliases)}, actor)
    complaints = list(complaints) if complaints is not None else \
        [json.loads(Path(p).read_text(encoding="utf-8")) for p in complaint_files]
    if not complaints:
        raise ValueError("No complaint in this case yet.")
    seeds, victims = {}, set()
    for c in complaints:
        s = find_seeds(txns, c, exclude=set(seeds))
        seeds.update(s)
        victims.add(c["victim_account"])
        audit.append("SEED", {"case_id": c["case_id"], "matched_fraud_txns": len(s),
                              "reported_fraud_txns": len(c["fraud_transactions"])}, actor)
    events = build_events(txns, res)
    det = detect(txns, res, stmts)
    audit.append("DETECT", {"accounts_scored": int(len(det)), "high": int((det.risk == "HIGH").sum())}, actor)
    return Case(stmts, txns, res, events, seeds, victims, complaints, det, audit, reversals)


def detect_as_of(case: Case, as_of: datetime | None):
    """Mule scores using only what was known at `as_of` (no hindsight). `None` = all statements.

    A replay at 'complaint + 30 min' must not use behaviour that happens afterwards: it would label
    an account a mule because of money it moves later, and it would measure dwell time from
    withdrawals that have not happened yet. Results are cached per time on the case.
    """
    if as_of is None:
        return case.det
    cache = case.__dict__.setdefault("_det_cache", {})
    key = pd.Timestamp(as_of).isoformat()
    if key in cache:
        return cache[key]
    cut = case.txns[case.txns.ts <= as_of]
    if cut.empty:
        return case.det
    ids = set(cut.uid)
    pairs = case.res.pairs
    if len(pairs):
        pairs = pairs[pairs.debit_uid.isin(ids) & pairs.credit_uid.isin(ids)]
    res = Resolution(pairs=pairs, cp_node=case.res.cp_node, aliases=case.res.aliases, node_info=case.res.node_info)
    det = detect(cut, res, case.stmts)
    if len(cache) >= 64:
        cache.pop(next(iter(cache)))
    cache[key] = det
    return det


def plan_case(case: Case, as_of: datetime | None, rule="proportional", response_delay_min=None, actor="demo-IO"):
    det = detect_as_of(case, as_of)
    plan = make_plan(case.events, case.stmts, case.seeds, case.victims, det, case.res,
                     as_of=as_of, rule=rule, response_delay_min=response_delay_min)
    case.audit.append("PLAN", {"as_of": str(as_of), "rule": rule, "holdable_now": plan.summary["holdable_now"],
                               "accounts_to_lien": plan.summary["accounts_to_lien"]}, actor)
    return plan


def case_meta(case: Case) -> dict:
    meta = {}
    for c in case.complaints:
        first = min(datetime.fromisoformat(f["ts"]) for f in c["fraud_transactions"])
        meta[c["case_id"]] = {"victim": c["victim_account"],
                              "total": sum(f["amount"] for f in c["fraud_transactions"]),
                              "complaint_hours": (datetime.fromisoformat(c["complaint_ts"]) - first).total_seconds() / 3600}
    return meta
