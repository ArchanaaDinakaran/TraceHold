"""Cases, statement uploads and complaints."""
from __future__ import annotations

import hashlib
import re
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tracehold.banks import bank_name
from tracehold.ingest import SUPPORTED, parse_statement

from ..audit import CaseAudit
from ..config import get_settings
from ..db import Case, CaseFile, Complaint, SessionLocal, User, get_db, now
from ..security import INVESTIGATORS, get_case_for, require_roles
from ..service import case_dir, formats_all, records

router = APIRouter(prefix="/api/cases", tags=["cases"])
STATUSES = ("Open", "Holds requested", "Under review", "Closed")
investigator = require_roles(*INVESTIGATORS)


def _ts(d: datetime | None) -> str | None:
    return d.isoformat() + "Z" if d else None


def case_out(c: Case) -> dict:
    return {"id": c.id, "ref": f"TH-{c.id:04d}", "title": c.title, "station": c.station, "status": c.status,
            "is_demo": c.is_demo, "owner": c.owner.username, "owner_name": c.owner.full_name,
            "created_at": _ts(c.created_at), "statements": len(c.active_files), "complaints": len(c.active_complaints)}


def file_out(f: CaseFile) -> dict:
    return {"id": f.id, "filename": f.filename, "sha256": f.sha256, "size_bytes": f.size_bytes, "bank": f.bank,
            "bank_name": bank_name(f.bank, None) if f.bank else None, "account": f.account, "holder": f.holder,
            "rows": f.rows, "reconciled": f.reconciled, "layout": f.layout, "date_only": f.date_only,
            "uploaded_by": f.uploaded_by, "uploaded_at": _ts(f.uploaded_at),
            "removed": f.removed_at is not None, "removed_by": f.removed_by, "removed_at": _ts(f.removed_at)}


def complaint_out(c: Complaint) -> dict:
    return {"id": c.id, "complaint_id": c.complaint_id, "ack_no": c.ack_no, "victim_account": c.victim_account,
            "complaint_ts": c.complaint_ts.isoformat(), "fraud_transactions": c.fraud_transactions,
            "amount": comp_amount(c), "created_by": c.created_by, "removed": c.removed_at is not None}


def comp_amount(c: Complaint) -> float:
    return round(sum(t["amount"] for t in c.fraud_transactions), 2)


# ------------------------------------------------------------------ cases
class NewCase(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    station: str = Field(default="", max_length=200)


class CaseUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    status: str | None = None


@router.get("")
def list_cases(user: User = Depends(investigator), db: Session = Depends(get_db)):
    q = select(Case).order_by(Case.id.desc())
    if user.role == "officer":
        q = q.where(Case.owner_id == user.id)
    elif user.station:
        q = q.join(User, Case.owner_id == User.id).where(User.station == user.station)
    return [case_out(c) for c in db.scalars(q)]


@router.post("", status_code=201)
def new_case(body: NewCase, user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = Case(title=body.title.strip(), station=(body.station.strip() or user.station or ""), owner_id=user.id)
    db.add(c)
    db.flush()
    CaseAudit(c.id).append("CASE_CREATED", {"title": c.title, "station": c.station}, user.username, db)
    db.commit()
    return case_out(c)


@router.get("/{case_id}")
def get_case(case_id: int, include_removed: bool = False, user: User = Depends(investigator),
             db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    files = c.files if include_removed else c.active_files
    comps = c.complaints if include_removed else c.active_complaints
    return {**case_out(c), "files": [file_out(f) for f in files], "complaint_list": [complaint_out(x) for x in comps]}


@router.patch("/{case_id}")
def update_case(case_id: int, body: CaseUpdate, user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    changes = {}
    if body.status is not None:
        if body.status not in STATUSES:
            raise HTTPException(400, f"Status must be one of {STATUSES}.")
        c.status, changes["status"] = body.status, body.status
    if body.title is not None:
        c.title, changes["title"] = body.title.strip(), body.title.strip()
    if changes:
        CaseAudit(c.id).append("CASE_UPDATED", changes, user.username, db)
    db.commit()
    return case_out(c)


# ------------------------------------------------------------------ statements
def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", Path(name).name)[:120] or "file"


def _check_xlsx(path: Path, limit_mb: int):
    """An .xlsx is a zip archive: refuse archives that expand to an unreasonable size (zip bombs)."""
    try:
        with zipfile.ZipFile(path) as z:
            total = sum(i.file_size for i in z.infolist())
    except zipfile.BadZipFile:
        raise ValueError("This .xlsx file is damaged or not really an Excel file.")
    if total > limit_mb * 1024 * 1024:
        raise ValueError(f"This Excel file expands to more than {limit_mb} MB; refused.")


def _parse_checked(path: Path, formats: list[dict]):
    if path.suffix.lower() == ".xlsx":
        _check_xlsx(path, get_settings().max_unzipped_mb)
    return parse_statement(path, formats)


def store_statement(db: Session, case: Case, filename: str, data: bytes, user: User) -> dict:
    """Store an uploaded statement unchanged, validate it by parsing, record its metadata."""
    s = get_settings()
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        return {"filename": filename, "result": "rejected", "reason": "Use CSV, Excel (.xlsx) or PDF."}
    if len(data) > s.max_upload_mb * 1024 * 1024:
        return {"filename": filename, "result": "rejected", "reason": f"Larger than {s.max_upload_mb} MB."}
    sha = hashlib.sha256(data).hexdigest()
    dup = db.scalar(select(CaseFile).where(CaseFile.case_id == case.id, CaseFile.sha256 == sha))
    if dup and dup.removed_at is None:
        return {"filename": filename, "result": "duplicate", "reason": f"Same file already in case as {dup.filename}.",
                "file": file_out(dup)}
    if dup:                                     # the same evidence added back after removal
        clash = db.scalar(select(CaseFile).where(CaseFile.case_id == case.id, CaseFile.account == dup.account,
                                                 CaseFile.removed_at.is_(None)))
        if clash:
            return {"filename": filename, "result": "rejected",
                    "reason": f"A statement for account {dup.account} is already in this case ({clash.filename})."}
        dup.removed_at, dup.removed_by = None, None
        CaseAudit(case.id).append("RESTORE_FILE", {"file": dup.filename, "sha256": sha}, user.username, db)
        db.commit()
        return {"filename": filename, "result": "restored", "file": file_out(dup)}
    dest = case_dir(case.id) / "statements" / f"{sha[:10]}_{_safe(filename)}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    try:
        st = _parse_checked(dest, formats_all(db))
    except Exception as e:  # noqa: BLE001
        dest.unlink(missing_ok=True)            # never became evidence: it could not be read
        return {"filename": filename, "result": "rejected", "reason": f"Could not read this statement: {e}"}
    other = db.scalar(select(CaseFile).where(CaseFile.case_id == case.id, CaseFile.account == st.account,
                                             CaseFile.removed_at.is_(None)))
    if other:
        dest.unlink(missing_ok=True)
        return {"filename": filename, "result": "rejected",
                "reason": f"A statement for account {st.account} is already in this case ({other.filename}). "
                          f"Remove it first to replace it."}
    f = CaseFile(case_id=case.id, filename=filename, stored_path=str(dest), sha256=sha, size_bytes=len(data),
                 bank=st.bank, account=st.account, holder=st.holder, rows=st.recon["rows"],
                 reconciled=st.recon["passed"], layout=st.fmt, date_only=st.date_only, uploaded_by=user.username)
    db.add(f)
    CaseAudit(case.id).append("UPLOAD", {"file": filename, "sha256": sha, "bank": st.bank, "account": st.account,
                                         "rows": st.recon["rows"], "reconciled": st.recon["passed"],
                                         "layout": st.fmt}, user.username, db)
    db.commit()
    warnings = []
    if not st.recon["passed"]:
        warnings.append(f"Balances do not reconcile on rows {st.recon['row_mismatches'][:5]}; check the file.")
    if st.date_only:
        warnings.append("This statement has dates without times: the order within a day follows the row order, "
                        "and matches with other banks are limited to the same day unless a reference number agrees.")
    return {"filename": filename, "result": "added", "file": file_out(f), "warning": " ".join(warnings) or None}


async def read_upload(up: UploadFile, limit_bytes: int) -> bytes | None:
    """Read at most limit+1 bytes, in chunks: an oversized upload is refused without loading it all."""
    chunks, total = [], 0
    while True:
        chunk = await up.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _store_in_own_session(case_id: int, filename: str, data: bytes, user_id: int) -> dict:
    with SessionLocal() as db:
        return store_statement(db, db.get(Case, case_id), filename, data, db.get(User, user_id))


@router.post("/{case_id}/statements")
async def upload_statements(case_id: int, files: list[UploadFile] = File(...), user: User = Depends(investigator),
                            db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    limit = get_settings().max_upload_mb * 1024 * 1024
    out = []
    for up in files:
        name = up.filename or "statement"
        data = await read_upload(up, limit)
        if data is None:
            out.append({"filename": name, "result": "rejected",
                        "reason": f"Larger than {get_settings().max_upload_mb} MB."})
            continue
        # parsing PDFs / spreadsheets is CPU work: keep it off the event loop
        out.append(await run_in_threadpool(_store_in_own_session, c.id, name, data, user.id))
    return out


@router.get("/{case_id}/statements")
def list_statements(case_id: int, include_removed: bool = False, user: User = Depends(investigator),
                    db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    return [file_out(f) for f in (c.files if include_removed else c.active_files)]


def _file(c: Case, file_id: int, active_only: bool = True) -> CaseFile:
    f = next((x for x in c.files if x.id == file_id and (x.removed_at is None or not active_only)), None)
    if not f:
        raise HTTPException(404, "File not found.")
    return f


@router.get("/{case_id}/statements/{file_id}/download")
def download_statement(case_id: int, file_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    f = _file(c, file_id, active_only=False)        # removed evidence stays downloadable
    CaseAudit(c.id).append("DOWNLOAD", {"file": f.filename, "sha256": f.sha256}, user.username)
    return FileResponse(f.stored_path, filename=f.filename)


@router.delete("/{case_id}/statements/{file_id}")
def delete_statement(case_id: int, file_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    """Takes the statement out of the analysis. The original file is kept (chain of custody)."""
    c = get_case_for(user, db, case_id)
    f = _file(c, file_id)
    f.removed_at, f.removed_by = now(), user.username
    CaseAudit(c.id).append("REMOVE_FILE", {"file": f.filename, "sha256": f.sha256, "kept_on_disk": True},
                           user.username, db)
    db.commit()
    return {"ok": True, "kept_on_disk": True}


@router.get("/{case_id}/statements/{file_id}/debits")
def statement_debits(case_id: int, file_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    """Outgoing payments in one statement: the officer ticks the fraudulent ones to record a complaint."""
    c = get_case_for(user, db, case_id)
    f = _file(c, file_id)
    st = parse_statement(f.stored_path, formats_all(db))
    d = st.rows[st.rows.direction == "D"][["ts", "amount", "ref", "narration", "mode"]].sort_values("ts", ascending=False)
    return {"account": st.account, "holder": st.holder, "rows": records(d)}


# ------------------------------------------------------------------ complaints
class FraudTxn(BaseModel):
    ref: str | None = Field(default=None, max_length=40)
    amount: float = Field(gt=0)
    ts: datetime


class NewComplaint(BaseModel):
    complaint_id: str | None = Field(default=None, max_length=32)
    ack_no: str | None = None
    victim_account: str = Field(min_length=6, max_length=32)
    complaint_ts: datetime
    fraud_transactions: list[FraudTxn] = Field(min_length=1, max_length=500)

    @field_validator("ack_no")
    @classmethod
    def ack_digits(cls, v):
        if v and not re.fullmatch(r"\d{14}", v):
            raise ValueError("NCRP acknowledgement number must be 14 digits")
        return v or None


@router.get("/{case_id}/complaints")
def list_complaints(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    return [complaint_out(x) for x in get_case_for(user, db, case_id).active_complaints]


@router.post("/{case_id}/complaints", status_code=201)
def add_complaint(case_id: int, body: NewComplaint, user: User = Depends(investigator), db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    n = db.scalar(select(func.count()).select_from(Complaint).where(Complaint.case_id == c.id)) + 1
    cid = (body.complaint_id or f"CASE-{n:02d}").strip()
    if any(x.complaint_id == cid for x in c.complaints):
        raise HTTPException(409, f"Complaint {cid} already exists in this case.")
    comp = Complaint(case_id=c.id, complaint_id=cid, ack_no=body.ack_no, victim_account=body.victim_account,
                     complaint_ts=body.complaint_ts.replace(tzinfo=None),
                     fraud_transactions=[{"ref": t.ref, "amount": round(t.amount, 2),
                                          "ts": t.ts.replace(tzinfo=None).isoformat(timespec="seconds")}
                                         for t in body.fraud_transactions],
                     created_by=user.username)
    db.add(comp)
    CaseAudit(c.id).append("COMPLAINT", {"complaint_id": cid, "ack_no": body.ack_no,
                                         "victim_account": body.victim_account,
                                         "fraud_payments": len(body.fraud_transactions),
                                         "amount": comp_amount(comp)}, user.username, db)
    db.commit()
    warn = None if any(f.account == body.victim_account for f in c.active_files) else \
        "No statement for the victim's account in this case yet; upload it so the payments can be traced."
    return {**complaint_out(comp), "warning": warn}


@router.delete("/{case_id}/complaints/{complaint_pk}")
def delete_complaint(case_id: int, complaint_pk: int, user: User = Depends(investigator),
                     db: Session = Depends(get_db)):
    c = get_case_for(user, db, case_id)
    comp = next((x for x in c.active_complaints if x.id == complaint_pk), None)
    if not comp:
        raise HTTPException(404, "Complaint not found.")
    comp.removed_at, comp.removed_by = now(), user.username
    CaseAudit(c.id).append("REMOVE_COMPLAINT", {"complaint_id": comp.complaint_id}, user.username, db)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ demo
def ensure_demo_data():
    import json
    d = get_settings().demo_data_dir
    if not (d / "statements" / "ring1_batch1").exists():
        from tracehold.generator import build_default_world
        build_default_world(out_dir=d)
    if not (d / "eval.json").exists():
        from tracehold.detect import evaluate
        m = evaluate(str(d / "ground_truth"))
        m["rules"].pop("false_positives", None)
        (d / "eval.json").write_text(json.dumps(m, default=str), encoding="utf-8")
    return d


def _demo_only():
    if not get_settings().demo_mode:
        raise HTTPException(404, "Demo cases are only available in demo mode.")


def _add_demo_files(db, case, user, batch: str, complaint_ids: list[str]):
    import json
    d = ensure_demo_data()
    for p in sorted((d / "statements" / batch).glob("*")):
        if p.suffix.lower() in SUPPORTED:
            store_statement(db, case, p.name, p.read_bytes(), user)
    for cid in complaint_ids:
        j = json.loads((d / "complaints" / f"{cid}.json").read_text(encoding="utf-8"))
        add_complaint(case.id, NewComplaint(complaint_id=j["case_id"], ack_no=j.get("ack_no"),
                                            victim_account=j["victim_account"], complaint_ts=j["complaint_ts"],
                                            fraud_transactions=j["fraud_transactions"]), user, db)


@router.post("/demo", status_code=201)
def create_demo(user: User = Depends(investigator), db: Session = Depends(get_db)):
    _demo_only()
    c = Case(title="Demo: investment-fraud mule ring", station="Cyber Crime PS (demo)", owner_id=user.id,
             is_demo=True)
    db.add(c)
    db.flush()
    CaseAudit(c.id).append("CASE_CREATED", {"title": c.title, "demo": True}, user.username, db)
    db.commit()
    _add_demo_files(db, c, user, "ring1_batch1", ["CASE-01", "CASE-02"])
    db.refresh(c)
    return case_out(c)


@router.post("/{case_id}/demo-batch2")
def demo_batch2(case_id: int, user: User = Depends(investigator), db: Session = Depends(get_db)):
    _demo_only()
    c = get_case_for(user, db, case_id)
    if not c.is_demo:
        raise HTTPException(400, "Only for demo cases.")
    if any(x.complaint_id == "CASE-03" for x in c.complaints):
        raise HTTPException(409, "Batch 2 is already in this case.")
    _add_demo_files(db, c, user, "ring1_batch2", ["CASE-03"])
    db.refresh(c)
    return case_out(c)
