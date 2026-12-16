"""Analysis views of a case: evidence, timeline, hold plan, money-trail graph, delay curves, mule scores,
link review, reports and the audit log. Query parameters shared by the plan views:
  as_of  = 'latest' (default) | 'golden' (first complaint + settings timeline.golden_hour_min, default 30 min) | ISO date-time
  rule   = proportional (default) | fifo | libr | taint_first
  delay  = minutes until the bank places the hold (default 60)
"""
from __future__ import annotations

import json
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tracehold.pipeline import case_meta
from tracehold.report import write_all

from .. import service
from ..audit import CaseAudit
from ..config import get_settings
from ..db import LinkDecision, User, get_db, now
from ..security import INVESTIGATORS, get_case_for, require_roles

router = APIRouter(prefix="/api/cases", tags=["analysis"])
investigator = require_roles(*INVESTIGATORS)

AsOf = Query("latest", description="'latest', 'golden' or ISO date-time")
Rule = Query("proportional", description="proportional | fifo | libr | taint_first")
Delay = Query(60, ge=0, le=1440, description="minutes until the bank places the hold")


@router.get("/{case_id}/timeline")
def timeline(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec = service.analysis(get_case_for(user, db, case_id))
    return service.clean(service.timeline(ec))


@router.get("/{case_id}/evidence")
def evidence(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    return service.evidence(service.analysis(get_case_for(user, db, case_id)))


@router.get("/{case_id}/plan")
def plan(case_id: int, as_of: str = AsOf, rule: str = Rule, delay: int = Delay,
         user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec, p, t = service.plan(get_case_for(user, db, case_id), as_of, rule, delay, user.username)
    return service.plan_view(ec, p, t)


@router.get("/{case_id}/graph")
def graph(case_id: int, as_of: str = AsOf, rule: str = Rule, user: User = Depends(investigator),
          db: Session = Depends(get_db)):
    ec, p, t = service.plan(get_case_for(user, db, case_id), as_of, rule, 60, user.username)
    return {"as_of": service.clean(t) or "latest", **service.graph(ec, p)}


@router.get("/{case_id}/delay-curves")
def delay_curves(case_id: int, rule: str = Rule, user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec, p, _ = service.plan(get_case_for(user, db, case_id), "latest", rule, 60, user.username)
    return service.delay_curves(ec, p)


@router.get("/{case_id}/detections")
def detections(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    """Mule-risk scores. They only rank accounts for attention; hold amounts come from traced money."""
    return service.detections(service.analysis(get_case_for(user, db, case_id)))


@router.get("/{case_id}/accounts/{account}/rows")
def account_rows(case_id: int, account: str, user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec = service.analysis(get_case_for(user, db, case_id))
    if account not in ec.stmts:
        raise HTTPException(404, "No statement for this account in the case.")
    return service.statement_rows(ec, account)


# ------------------------------------------------------------------ link review
@router.get("/{case_id}/links")
def links(case_id: int, needs_review: bool = False, user: User = Depends(investigator),
          db: Session = Depends(get_db)):
    """Every cross-bank link the engine made, with the evidence for it. needs_review=true lists only links
    matched without a full reference, or where another row fitted equally well."""
    c = get_case_for(user, db, case_id)
    return service.links(service.analysis(c), c.id, needs_review)


class LinkDecisionIn(BaseModel):
    debit_uid: str = Field(max_length=64)
    credit_uid: str = Field(max_length=64)
    decision: str = Field(pattern="^(confirmed|rejected|undo)$")
    note: str = Field(default="", max_length=500)


@router.post("/{case_id}/links/decisions")
def decide_link(case_id: int, body: LinkDecisionIn, user: User = Depends(investigator),
                db: Session = Depends(get_db)):
    """Confirm or reject a link (or undo a decision). Rejected links are never used to trace money;
    confirmed links are used even outside the automatic time window. Every decision is audited."""
    c = get_case_for(user, db, case_id)
    ec = service.analysis(c)
    rows = ec.txns.set_index("uid")
    for uid, direction in ((body.debit_uid, "D"), (body.credit_uid, "C")):
        if uid not in rows.index or rows.loc[uid].direction != direction:
            raise HTTPException(400, f"{uid} is not a {'debit' if direction == 'D' else 'credit'} row in this case.")
    d, cr = rows.loc[body.debit_uid], rows.loc[body.credit_uid]
    if body.decision == "confirmed":
        if d.account == cr.account:
            raise HTTPException(400, "Both rows are in the same account.")
        if abs(d.amount - cr.amount) > 0.005:
            raise HTTPException(400, "Amounts differ; a link must move the same amount.")
    existing = db.scalar(select(LinkDecision).where(LinkDecision.case_id == c.id,
                                                    LinkDecision.debit_uid == body.debit_uid,
                                                    LinkDecision.credit_uid == body.credit_uid))
    if body.decision == "undo":
        if not existing:
            raise HTTPException(404, "No decision to undo.")
        db.delete(existing)
    elif existing:
        existing.decision, existing.note, existing.decided_by, existing.decided_at = \
            body.decision, body.note, user.username, now()
    else:
        db.add(LinkDecision(case_id=c.id, debit_uid=body.debit_uid, credit_uid=body.credit_uid,
                            decision=body.decision, note=body.note, decided_by=user.username))
    CaseAudit(c.id).append(f"LINK_{body.decision.upper()}", {"debit": body.debit_uid, "credit": body.credit_uid,
                                                             "amount": float(d.amount), "note": body.note},
                           user.username, db)
    db.commit()
    db.expire_all()
    return {"ok": True, "decision": body.decision}


# ------------------------------------------------------------------ reports
REPORT_FILES = {"case_report.pdf": "application/pdf", "hold_plan.csv": "text/csv",
                "next_requests.csv": "text/csv", "notices.zip": "application/zip",
                "manifest.json": "application/json"}


@router.post("/{case_id}/reports", status_code=201)
def make_report(case_id: int, as_of: str = AsOf, rule: str = Rule, delay: int = Delay,
                user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    ec, p, t = service.plan(c, as_of, rule, delay, user.username)
    rid = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out = service.case_dir(c.id) / "reports" / rid
    ev = get_settings().demo_data_dir / "eval.json"
    metrics = json.loads(ev.read_text(encoding="utf-8")) if (c.is_demo and ev.exists()) else None
    decisions = service.decisions_for(db, c.id)
    head = CaseAudit(c.id).head()
    write_all(p, ec.det, ec.stmts, ec.audit, out, case_meta(ec), metrics, manifest_extra={
        "case_ref": f"TH-{c.id:04d}", "case_version": ec.version, "generated_by": user.username,
        "audit_head_signature": head["head_signature"],
        "link_decisions": {k: sorted(map(list, v)) for k, v in decisions.items()},
        "links_used": int(len(ec.res.pairs)),
        "links_needing_review": int(ec.res.pairs.needs_review.sum()) if len(ec.res.pairs) else 0})
    with zipfile.ZipFile(out / "notices.zip", "w") as z:
        for f in sorted((out / "notices").glob("*.md")):
            z.write(f, f.name)
    CaseAudit(c.id).append("REPORT", {"report_id": rid, "as_of": service.clean(t), "rule": rule,
                                      "case_version": ec.version}, user.username)
    return {"report_id": rid, "files": [n for n in REPORT_FILES if (out / n).exists()]}


@router.get("/{case_id}/reports/{report_id}/{name}")
def get_report_file(case_id: int, report_id: str, name: str, user: User = Depends(investigator),
                    db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    if name not in REPORT_FILES or not report_id.replace("_", "").isdigit():
        raise HTTPException(404, "Not found.")
    path = service.case_dir(c.id) / "reports" / report_id / name
    if not path.exists():
        raise HTTPException(404, "Not found.")
    return FileResponse(path, media_type=REPORT_FILES[name], filename=f"TH-{c.id:04d}_{name}")


@router.get("/{case_id}/notices/{report_id}")
def notices_preview(case_id: int, report_id: str, user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    d = service.case_dir(c.id) / "reports" / report_id / "notices"
    if not report_id.replace("_", "").isdigit() or not d.exists():
        raise HTTPException(404, "Not found.")
    return [{"name": f.name, "markdown": f.read_text(encoding="utf-8")} for f in sorted(d.glob("*.md"))]


# ------------------------------------------------------------------ audit
@router.get("/{case_id}/audit")
def audit(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    """The chain is intact if every entry's hash checks out. head_signature (HMAC with the server key)
    lets anyone holding the key confirm the head was produced by this server."""
    c = get_case_for(user, db, case_id)
    a = CaseAudit(c.id)
    head = a.head()
    return {"intact": head["intact"], "verified_entries": head["entries"], "head_hash": head["head_hash"],
            "head_signature": head["head_signature"], "entries": a.entries()}
