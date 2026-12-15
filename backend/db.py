"""Database models (SQLAlchemy 2). Works on SQLite (dev) and PostgreSQL (production)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine,
                        event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def now() -> datetime:
    """UTC, stored without tzinfo (SQLite has no timezone type). The API returns it with 'Z'."""
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))           # officer | supervisor | admin | bank
    # Unit / police station. A supervisor with a station sees only that station's cases;
    # a supervisor without one (state level) sees all.
    station: Mapped[str | None] = mapped_column(String(200), nullable=True)
    bank_code: Mapped[str | None] = mapped_column(String(8), nullable=True)   # for bank nodal officers (M4)
    salt: Mapped[str] = mapped_column(String(64))
    pw_hash: Mapped[str] = mapped_column(String(128))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Bumped on password change / deactivation: every token issued before is then rejected.
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    # Two-factor sign-in (RFC 6238 TOTP). pending = enrolment started but not yet confirmed with a code;
    # last_step = time step of the last accepted code, so a code cannot be replayed.
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_pending: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Case(Base):
    __tablename__ = "cases"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    station: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(32), default="Open")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    owner: Mapped[User] = relationship()
    files: Mapped[list["CaseFile"]] = relationship(back_populates="case", cascade="all, delete-orphan",
                                                   order_by="CaseFile.id")
    complaints: Mapped[list["Complaint"]] = relationship(back_populates="case", cascade="all, delete-orphan",
                                                         order_by="Complaint.id")

    @property
    def active_files(self) -> list["CaseFile"]:
        return [f for f in self.files if f.removed_at is None]

    @property
    def active_complaints(self) -> list["Complaint"]:
        return [c for c in self.complaints if c.removed_at is None]


class CaseFile(Base):
    """An uploaded statement, stored byte-for-byte. Never modified and never deleted: removal only
    takes it out of the analysis (removed_at), the original bytes stay for the chain of custody."""
    __tablename__ = "case_files"
    __table_args__ = (UniqueConstraint("case_id", "sha256"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    bank: Mapped[str | None] = mapped_column(String(8), nullable=True)
    account: Mapped[str | None] = mapped_column(String(32), nullable=True)
    holder: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reconciled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    layout: Mapped[str | None] = mapped_column(String(80), nullable=True)
    date_only: Mapped[bool] = mapped_column(Boolean, default=False)
    uploaded_by: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    removed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    case: Mapped[Case] = relationship(back_populates="files")


class Complaint(Base):
    __tablename__ = "complaints"
    __table_args__ = (UniqueConstraint("case_id", "complaint_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    complaint_id: Mapped[str] = mapped_column(String(32))      # e.g. CASE-01
    ack_no: Mapped[str | None] = mapped_column(String(20), nullable=True)
    victim_account: Mapped[str] = mapped_column(String(32))
    complaint_ts: Mapped[datetime] = mapped_column(DateTime)
    fraud_transactions: Mapped[list] = mapped_column(JSON)     # [{ref, amount, ts}]
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    removed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    case: Mapped[Case] = relationship(back_populates="complaints")

    def as_engine_dict(self) -> dict:
        return {"case_id": self.complaint_id, "ack_no": self.ack_no, "victim_account": self.victim_account,
                "complaint_ts": self.complaint_ts.isoformat(timespec="seconds"),
                "fraud_transactions": self.fraud_transactions}


class LinkDecision(Base):
    """An officer's decision on a cross-bank link (debit row in one statement = credit row in another)."""
    __tablename__ = "link_decisions"
    __table_args__ = (UniqueConstraint("case_id", "debit_uid", "credit_uid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)
    debit_uid: Mapped[str] = mapped_column(String(64))
    credit_uid: Mapped[str] = mapped_column(String(64))
    decision: Mapped[str] = mapped_column(String(16))          # confirmed | rejected
    note: Mapped[str] = mapped_column(String(500), default="")
    decided_by: Mapped[str] = mapped_column(String(64))
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class StatementFormat(Base):
    """A saved column mapping for a real bank's statement layout ({role: column header})."""
    __tablename__ = "statement_formats"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    bank: Mapped[str | None] = mapped_column(String(8), nullable=True)
    columns: Mapped[dict] = mapped_column(JSON)
    date_format: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    def as_engine_dict(self) -> dict:
        return {"name": self.name, "bank": self.bank, "columns": self.columns, "date_format": self.date_format}


class AuditEntry(Base):
    """Hash-chained, append-only audit log per case (each entry stores the previous entry's hash)."""
    __tablename__ = "audit_entries"
    __table_args__ = (UniqueConstraint("case_id", "seq"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(Integer, index=True)
    seq: Mapped[int] = mapped_column(Integer)
    ts: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(32))
    details: Mapped[str] = mapped_column(Text)        # canonical JSON text (hashed as stored)
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64))


_engine = None
_Session = None


def engine():
    global _engine, _Session
    if _engine is None:
        s = get_settings()
        if s.database_url.startswith("sqlite"):
            s.data_dir.mkdir(parents=True, exist_ok=True)
            _engine = create_engine(s.database_url, connect_args={"check_same_thread": False, "timeout": 30})

            @event.listens_for(_engine, "connect")
            def _fk(dbapi_conn, _):
                dbapi_conn.execute("PRAGMA foreign_keys=ON")
                dbapi_conn.execute("PRAGMA journal_mode=WAL")
        else:
            _engine = create_engine(s.database_url, pool_pre_ping=True)
        _Session = sessionmaker(bind=_engine, expire_on_commit=False)
        migrate(_engine)
    return _engine


def migrate(eng) -> None:
    """Bring the schema up to date with Alembic (backend/migrations). A database created before
    migrations existed is recognised and stamped at the first revision, then upgraded."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "backend" / "migrations"))
    with eng.begin() as conn:
        cfg.attributes["connection"] = conn
        tables = set(inspect(conn).get_table_names())
        if "alembic_version" not in tables and "users" in tables:
            command.stamp(cfg, "0001")
        command.upgrade(cfg, "head")


def SessionLocal():
    engine()
    return _Session()


def reset_engine():
    """Tests: drop the cached engine so a new DATABASE_URL takes effect."""
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    _engine, _Session = None, None


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
