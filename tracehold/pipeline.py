"""End-to-end case pipeline: statements + complaints -> plan + report."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .detect import detect
from .ingest import AuditLog, load_statements, statement_files
from .plan import make_plan
from .resolve import find_seeds, resolve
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


def load_case(statement_dirs, complaint_files, audit_path, actor="demo-IO", statement_paths=None,
              log_ingest=True) -> Case:
    """statement_dirs: folders of statements (or pass statement_paths: explicit files).
    log_ingest=False when uploads were already logged (saved cases log UPLOAD once, at upload time)."""
    audit = AuditLog(audit_path)
    paths = list(statement_paths) if statement_paths is not None else statement_files(*statement_dirs)
    if not paths:
        raise ValueError("No bank statements in this case yet.")
    stmts, txns = load_statements(paths, audit if log_ingest else None, actor)
    if not log_ingest:
        bad = [s.account for s in stmts.values() if not s.recon["passed"]]
        audit.append("ANALYSE", {"statements": len(stmts), "reconciliation_failed": bad}, actor)
    res = resolve(txns)
    audit.append("RESOLVE", {"pairs": int(len(res.pairs)), "aliases": len(res.aliases)}, actor)
    complaints = [json.loads(Path(p).read_text(encoding="utf-8")) for p in complaint_files]
    if not complaints:
        raise ValueError("No complaint in this case yet.")
    seeds, victims = {}, set()
    for c in complaints:
        s = find_seeds(txns, c)
        seeds.update(s)
        victims.add(c["victim_account"])
        audit.append("SEED", {"case_id": c["case_id"], "matched_fraud_txns": len(s),
                              "reported_fraud_txns": len(c["fraud_transactions"])}, actor)
    events = build_events(txns, res)
    det = detect(txns, res, stmts)
    audit.append("DETECT", {"accounts_scored": int(len(det)), "high": int((det.risk == "HIGH").sum())}, actor)
    return Case(stmts, txns, res, events, seeds, victims, complaints, det, audit)


def plan_case(case: Case, as_of: datetime | None, rule="proportional", response_delay_min=60, actor="demo-IO"):
    plan = make_plan(case.events, case.stmts, case.seeds, case.victims, case.det, case.res,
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
