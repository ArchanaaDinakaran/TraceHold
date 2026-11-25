"""Database-backed, hash-chained audit log with the same interface as tracehold.ingest.AuditLog
(append / verify / entries), so the engine and report code can use it unchanged."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import func, select

from .db import AuditEntry, SessionLocal

GENESIS = "GENESIS"


def _digest(case_id: int, seq: int, ts: str, actor: str, action: str, details: str, prev: str) -> str:
    blob = json.dumps({"case_id": case_id, "seq": seq, "ts": ts, "actor": actor, "action": action,
                       "details": details, "prev_hash": prev}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


class CaseAudit:
    def __init__(self, case_id: int):
        self.case_id = case_id

    def append(self, action: str, details: dict, actor: str | None = None) -> dict:
        with SessionLocal() as db:
            last = db.scalars(select(AuditEntry).where(AuditEntry.case_id == self.case_id)
                              .order_by(AuditEntry.seq.desc()).limit(1)).first()
            seq = (last.seq + 1) if last else 1
            prev = last.entry_hash if last else GENESIS
            ts = datetime.now().isoformat(timespec="seconds")
            det = json.dumps(details, sort_keys=True, default=str)
            h = _digest(self.case_id, seq, ts, actor or "system", action, det, prev)
            e = AuditEntry(case_id=self.case_id, seq=seq, ts=ts, actor=actor or "system", action=action,
                           details=det, prev_hash=prev, entry_hash=h)
            db.add(e)
            db.commit()
            return self._row(e)

    def verify(self) -> tuple[bool, int]:
        prev, n = GENESIS, 0
        with SessionLocal() as db:
            for e in db.scalars(select(AuditEntry).where(AuditEntry.case_id == self.case_id)
                                .order_by(AuditEntry.seq)):
                if e.prev_hash != prev or e.seq != n + 1:
                    return False, n
                if _digest(e.case_id, e.seq, e.ts, e.actor, e.action, e.details, e.prev_hash) != e.entry_hash:
                    return False, n
                prev, n = e.entry_hash, n + 1
        return True, n

    def entries(self) -> list[dict]:
        with SessionLocal() as db:
            return [self._row(e) for e in db.scalars(select(AuditEntry).where(AuditEntry.case_id == self.case_id)
                                                      .order_by(AuditEntry.seq))]

    def count(self) -> int:
        with SessionLocal() as db:
            return db.scalar(select(func.count()).select_from(AuditEntry).where(AuditEntry.case_id == self.case_id))

    @staticmethod
    def _row(e: AuditEntry) -> dict:
        return {"seq": e.seq, "ts": e.ts, "actor": e.actor, "action": e.action, "details": json.loads(e.details),
                "prev_hash": e.prev_hash, "entry_hash": e.entry_hash}
