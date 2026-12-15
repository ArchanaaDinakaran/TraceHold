"""Database-backed, hash-chained audit log with the same interface as tracehold.ingest.AuditLog
(append / verify / entries), so the engine and report code can use it unchanged.

Tamper evidence:
- each entry stores the hash of the previous one, so editing or deleting history breaks the chain;
- the chain head is signed with the server key (HMAC-SHA256). Someone with database access but
  without the key can rewrite the chain, but cannot produce a valid head signature, and every
  report records the head hash and signature at the time it was made.
- append() can run inside the caller's transaction, so an action and its audit entry are saved
  together or not at all.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .db import AuditEntry, SessionLocal

GENESIS = "GENESIS"


def _digest(case_id: int, seq: int, ts: str, actor: str, action: str, details: str, prev: str) -> str:
    blob = json.dumps({"case_id": case_id, "seq": seq, "ts": ts, "actor": actor, "action": action,
                       "details": details, "prev_hash": prev}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def sign_head(case_id: int, n: int, head_hash: str | None) -> str:
    msg = f"tracehold-audit:{case_id}:{n}:{head_hash or GENESIS}".encode()
    return hmac.new(get_settings().secret_key.encode(), msg, hashlib.sha256).hexdigest()


class CaseAudit:
    def __init__(self, case_id: int):
        self.case_id = case_id

    def _add(self, db: Session, action: str, details: dict, actor: str | None) -> AuditEntry:
        last = db.scalars(select(AuditEntry).where(AuditEntry.case_id == self.case_id)
                          .order_by(AuditEntry.seq.desc()).limit(1)).first()
        seq = (last.seq + 1) if last else 1
        prev = last.entry_hash if last else GENESIS
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        det = json.dumps(details, sort_keys=True, default=str)
        h = _digest(self.case_id, seq, ts, actor or "system", action, det, prev)
        e = AuditEntry(case_id=self.case_id, seq=seq, ts=ts, actor=actor or "system", action=action,
                       details=det, prev_hash=prev, entry_hash=h)
        db.add(e)
        db.flush()
        return e

    def append(self, action: str, details: dict, actor: str | None = None, db: Session | None = None) -> dict:
        """With `db`: added to the caller's transaction (the caller commits). Without: committed on
        its own, retrying if a concurrent writer took the same sequence number."""
        if db is not None:
            return self._row(self._add(db, action, details, actor))
        for attempt in range(5):
            with SessionLocal() as own:
                try:
                    e = self._add(own, action, details, actor)
                    own.commit()
                    return self._row(e)
                except IntegrityError:
                    own.rollback()
                    if attempt == 4:
                        raise
        raise RuntimeError("unreachable")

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

    def head(self) -> dict:
        ok, n = self.verify()
        ents = self.entries()
        h = ents[-1]["entry_hash"] if ents else None
        return {"intact": ok, "entries": n, "head_hash": h, "head_signature": sign_head(self.case_id, n, h)}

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
