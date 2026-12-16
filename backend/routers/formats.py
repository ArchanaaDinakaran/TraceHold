"""Statement formats: column mappings for real bank layouts.

Most statements are read automatically by column meaning. When a bank's layout is unusual, an
officer previews the file, sees which columns were recognised, and saves a mapping once; every
later statement in that layout then reads without help.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tracehold import generic
from tracehold.ingest import SUPPORTED, read_lines

from ..config import get_settings
from ..db import StatementFormat, User, get_db
from ..security import require_roles
from ..service import clean, formats_all
from .cases import _parse_checked, read_upload

router = APIRouter(prefix="/api/formats", tags=["statement formats"])
staff = require_roles("officer", "supervisor", "admin")


def format_out(f: StatementFormat) -> dict:
    return {"id": f.id, "name": f.name, "bank": f.bank, "columns": f.columns, "date_format": f.date_format,
            "created_by": f.created_by}


@router.get("")
def list_formats(user: User = Depends(staff), db: Session = Depends(get_db)):
    return [format_out(f) for f in db.scalars(select(StatementFormat).order_by(StatementFormat.id))]


class NewFormat(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    bank: str | None = Field(default=None, max_length=8, description="IFSC bank code, e.g. SBIN")
    columns: dict[str, str] = Field(description="{role: column header}; roles: " + ", ".join(generic.ROLES))
    date_format: str | None = Field(default=None, max_length=40, description="strptime format, e.g. %d/%m/%Y")


@router.post("", status_code=201)
def add_format(body: NewFormat, user: User = Depends(require_roles("supervisor", "admin")),
               db: Session = Depends(get_db)):
    bad = set(body.columns) - set(generic.ROLES)
    if bad:
        raise HTTPException(400, f"Unknown roles {sorted(bad)}; use {list(generic.ROLES)}.")
    if not generic._complete({r: 0 for r in body.columns}):
        raise HTTPException(400, "A format needs date, narration and balance columns, plus debit and credit "
                                 "columns or an amount column.")
    if db.scalar(select(StatementFormat).where(StatementFormat.name == body.name)):
        raise HTTPException(409, "A format with this name exists.")
    f = StatementFormat(name=body.name, bank=(body.bank or "").upper() or None, columns=body.columns,
                        date_format=body.date_format, created_by=user.username)
    db.add(f)
    db.commit()
    return format_out(f)


def _preview(path: Path, formats: list[dict]) -> dict:
    lines = read_lines(path)
    out = {"first_rows": [list(map(str, r)) for r in lines[:40]]}
    try:
        hdr, roles = generic.find_header(lines)
        out["detected_header_row"] = hdr
        out["detected_columns"] = {r: str(lines[hdr][i]) for r, i in roles.items()}
    except ValueError as e:
        out["detected_header_row"], out["detected_columns"] = None, {}
        out["detection_problem"] = str(e)
    try:
        st = _parse_checked(path, formats)
        out["parsed"] = {"bank": st.bank, "account": st.account, "holder": st.holder, "layout": st.fmt,
                         "rows": st.recon["rows"], "reconciled": st.recon["passed"],
                         "row_mismatches": st.recon["row_mismatches"][:20], "date_only": st.date_only,
                         "first_transactions": st.rows.head(10)[["ts", "direction", "amount", "balance",
                                                                 "narration", "ref", "mode"]].to_dict("records")}
    except Exception as e:  # noqa: BLE001
        out["parsed"], out["parse_problem"] = None, str(e)
    return clean(out)


@router.post("/preview")
async def preview(file: UploadFile = File(...), user: User = Depends(staff), db: Session = Depends(get_db)):
    """Read a statement without adding it to any case: what was recognised, and whether it reconciles."""
    name = file.filename or "statement"
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise HTTPException(400, "Use CSV, Excel (.xlsx) or PDF.")
    data = await read_upload(file, get_settings().max_upload_mb * 1024 * 1024)
    if data is None:
        raise HTTPException(413, f"Larger than {get_settings().max_upload_mb} MB.")
    formats = formats_all(db)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / f"preview{suffix}"
        p.write_bytes(data)
        return await run_in_threadpool(_preview, p, formats)


settings_router = APIRouter(prefix="/api/settings", tags=["settings"])


@settings_router.get("")
def list_settings(user: User = Depends(staff)):
    """Every threshold the analysis uses, its current value and the reason for it (read-only;
    a deployment changes values through TRACEHOLD_CONFIG, so changes are reviewed, not clicked)."""
    from tracehold import settings
    return clean({"settings": settings.table(), "reference_files": ["banks_india", "cashout_counterparties"]})
