"""Analysis views of a case: evidence, timeline, hold plan, money-trail graph, delay curves, mule scores,
reports and the audit log. Query parameters shared by the plan views:
  as_of  = 'latest' (default) | 'golden' (first complaint + 30 min) | ISO date-time
  rule   = proportional (default) | fifo | libr | taint_first
  delay  = minutes until the bank places the hold (default 60)
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from tracehold.pipeline import case_meta
from tracehold.report import write_all

from ..audit import CaseAudit
from ..config import get_settings
from ..db import User, get_db
from ..security import INVESTIGATORS, get_case_for, require_roles
from .. import service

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
    return {"as_of": service.clean(t), **service.graph(ec, p)}


@router.get("/{case_id}/delay-curves")
def delay_curves(case_id: int, rule: str = Rule, user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec, p, _ = service.plan(get_case_for(user, db, case_id), "latest", rule, 60, user.username)
    return service.delay_curves(ec, p)


@router.get("/{case_id}/detections")
def detections(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    return service.detections(service.analysis(get_case_for(user, db, case_id)))


@router.get("/{case_id}/accounts/{account}/rows")
def account_rows(case_id: int, account: str, user: User = Depends(investigator), db: Session = Depends(get_db)):
    ec = service.analysis(get_case_for(user, db, case_id))
    if account not in ec.stmts:
        raise HTTPException(404, "No statement for this account in the case.")
    return service.statement_rows(ec, account)


# ------------------------------------------------------------------ reports
REPORT_FILES = {"case_report.pdf": "application/pdf", "hold_plan.csv": "text/csv",
                "next_requests.csv": "text/csv", "notices.zip": "application/zip"}


@router.post("/{case_id}/reports", status_code=201)
def make_report(case_id: int, as_of: str = AsOf, rule: str = Rule, delay: int = Delay,
                user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    ec, p, t = service.plan(c, as_of, rule, delay, user.username)
    rid = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out = service.case_dir(c.id) / "reports" / rid
    ev = get_settings().demo_data_dir / "eval.json"
    metrics = json.loads(ev.read_text(encoding="utf-8")) if ev.exists() else None
    write_all(p, ec.det, ec.stmts, ec.audit, out, case_meta(ec), metrics)
    with zipfile.ZipFile(out / "notices.zip", "w") as z:
        for f in sorted((out / "notices").glob("*.md")):
            z.write(f, f.name)
    CaseAudit(c.id).append("REPORT", {"report_id": rid, "as_of": service.clean(t), "rule": rule}, user.username)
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
    c = get_case_for(user, db, case_id)
    a = CaseAudit(c.id)
    ok, n = a.verify()
    return {"intact": ok, "verified_entries": n, "entries": a.entries()}
