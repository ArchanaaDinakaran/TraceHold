"""Users, saved cases and case files.

SQLite database + one folder per case:
    <home>/tracehold.db
    <home>/cases/<id>/statements/   uploaded statements (original bytes, never modified)
    <home>/cases/<id>/complaints/   complaint JSONs
    <home>/cases/<id>/audit.jsonl   hash-chained audit log for the case
Passwords are stored as salted PBKDF2-SHA256 hashes, never in plain text.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .ingest import SUPPORTED, AuditLog

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("officer", "supervisor")
STATUSES = ("Open", "Holds requested", "Under review", "Closed")
DEMO_PASSWORD = "tracehold-demo"
DEMO_USERS = {
    "officer": {"name": "Demo Investigating Officer", "role": "officer", "password": DEMO_PASSWORD},
    "supervisor": {"name": "Demo Supervisor (SP)", "role": "supervisor", "password": DEMO_PASSWORD},
}


def home() -> Path:
    return Path(os.environ.get("TRACEHOLD_HOME", ROOT / "data" / "app"))


def _conn() -> sqlite3.Connection:
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(h / "tracehold.db")
    c.row_factory = sqlite3.Row
    return c


def init():
    with _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, full_name TEXT, role TEXT,
            salt TEXT, pw_hash TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS cases (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, station TEXT,
            status TEXT DEFAULT 'Open', is_demo INTEGER DEFAULT 0, created_by TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS case_files (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id INTEGER,
            kind TEXT, filename TEXT, stored_path TEXT, sha256 TEXT, uploaded_by TEXT, uploaded_at TEXT);
        """)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(case_files)")}
        if "removed_at" not in cols:          # evidence is never deleted, only taken out of the analysis
            c.execute("ALTER TABLE case_files ADD COLUMN removed_at TEXT")
            c.execute("ALTER TABLE case_files ADD COLUMN removed_by TEXT")


# ------------------------------------------------------------------ users
def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def create_user(username: str, full_name: str, role: str, password: str):
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    salt = secrets.token_hex(16)
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO users VALUES (?,?,?,?,?,?)",
                  (username, full_name, role, salt, _hash(password, salt), _now()))


def ensure_users(users: dict):
    """users: {username: {name, role, password}}. Creates missing users only."""
    with _conn() as c:
        have = {r["username"] for r in c.execute("SELECT username FROM users")}
    for u, v in users.items():
        if u not in have:
            create_user(u, v.get("name", u), v.get("role", "officer"), v["password"])


def verify_user(username: str, password: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()
    if r and hmac.compare_digest(r["pw_hash"], _hash(password, r["salt"])):
        return {"username": r["username"], "name": r["full_name"], "role": r["role"]}
    return None


# ------------------------------------------------------------------ cases
def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def case_dir(case_id: int) -> Path:
    return home() / "cases" / str(case_id)


def audit(case_id: int) -> AuditLog:
    return AuditLog(case_dir(case_id) / "audit.jsonl")


def create_case(title: str, user: dict, station: str = "", is_demo: bool = False) -> int:
    with _conn() as c:
        cur = c.execute("INSERT INTO cases (title, station, status, is_demo, created_by, created_at) "
                        "VALUES (?,?,?,?,?,?)", (title.strip(), station.strip(), "Open", int(is_demo),
                                                 user["username"], _now()))
        cid = cur.lastrowid
    for sub in ("statements", "complaints"):
        (case_dir(cid) / sub).mkdir(parents=True, exist_ok=True)
    audit(cid).append("CASE_CREATED", {"title": title, "station": station}, user["username"])
    return cid


def list_cases(user: dict) -> list[dict]:
    q = ("SELECT c.*, (SELECT COUNT(*) FROM case_files f WHERE f.case_id=c.id AND f.kind='statement' AND f.removed_at IS NULL) n_stmt, "
         "(SELECT COUNT(*) FROM case_files f WHERE f.case_id=c.id AND f.kind='complaint' AND f.removed_at IS NULL) n_comp FROM cases c")
    with _conn() as c:
        if user["role"] == "supervisor":
            rows = c.execute(q + " ORDER BY c.id DESC").fetchall()
        else:
            rows = c.execute(q + " WHERE c.created_by=? ORDER BY c.id DESC", (user["username"],)).fetchall()
    return [dict(r) for r in rows]


def get_case(case_id: int) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    return dict(r) if r else None


def can_open(user: dict, case: dict) -> bool:
    return user["role"] == "supervisor" or case["created_by"] == user["username"]


def set_status(case_id: int, status: str, user: dict):
    with _conn() as c:
        c.execute("UPDATE cases SET status=? WHERE id=?", (status, case_id))
    audit(case_id).append("STATUS", {"status": status}, user["username"])


# ------------------------------------------------------------------ files
def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", Path(name).name)[:120] or "file"


def add_file(case_id: int, kind: str, filename: str, data: bytes, user: dict) -> tuple[Path, bool]:
    """Store an uploaded file unchanged. Returns (path, added). Same bytes twice -> not added again."""
    sha = hashlib.sha256(data).hexdigest()
    with _conn() as c:
        dup = c.execute("SELECT id, stored_path, removed_at FROM case_files WHERE case_id=? AND sha256=?",
                        (case_id, sha)).fetchone()
        if dup and dup["removed_at"]:          # the same evidence added back: restore it
            c.execute("UPDATE case_files SET removed_at=NULL, removed_by=NULL WHERE id=?", (dup["id"],))
            audit(case_id).append("RESTORE_FILE", {"file": filename, "sha256": sha}, user["username"])
            return Path(dup["stored_path"]), True
        if dup:
            return Path(dup["stored_path"]), False
    sub = "statements" if kind == "statement" else "complaints"
    dest = case_dir(case_id) / sub / _safe_name(filename)
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}_{sha[:8]}{dest.suffix}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    with _conn() as c:
        c.execute("INSERT INTO case_files (case_id, kind, filename, stored_path, sha256, uploaded_by, uploaded_at) "
                  "VALUES (?,?,?,?,?,?,?)", (case_id, kind, filename, str(dest), sha, user["username"], _now()))
    audit(case_id).append("UPLOAD", {"kind": kind, "file": filename, "sha256": sha}, user["username"])
    return dest, True


def remove_file(case_id: int, file_id: int, user: dict):
    with _conn() as c:
        r = c.execute("SELECT * FROM case_files WHERE id=? AND case_id=?", (file_id, case_id)).fetchone()
        if not r:
            return
        # Soft delete: the original bytes stay on disk (chain of custody); the file just leaves the analysis.
        c.execute("UPDATE case_files SET removed_at=?, removed_by=? WHERE id=?", (_now(), user["username"], file_id))
    audit(case_id).append("REMOVE_FILE", {"file": r["filename"], "sha256": r["sha256"], "kept_on_disk": True},
                          user["username"])


def files(case_id: int, kind: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM case_files WHERE case_id=? AND kind=? AND removed_at IS NULL ORDER BY id",
                         (case_id, kind)).fetchall()
    return [dict(r) for r in rows]


def add_complaint(case_id: int, complaint: dict, user: dict) -> Path:
    data = json.dumps(complaint, indent=2, default=str).encode()
    path, _ = add_file(case_id, "complaint", f"{complaint['case_id']}.json", data, user)
    return path


# ------------------------------------------------------------------ demo
def _copy_in(case_id: int, src_files, kind: str, user: dict):
    for p in src_files:
        add_file(case_id, kind, Path(p).name, Path(p).read_bytes(), user)


def create_demo_case(user: dict, data_dir: Path) -> int:
    cid = create_case("Demo: investment-fraud mule ring", user, "Cyber Crime PS (demo)",
                      is_demo=True)
    _copy_in(cid, sorted(p for p in (data_dir / "statements" / "ring1_batch1").glob("*")
                         if p.suffix.lower() in SUPPORTED), "statement", user)
    _copy_in(cid, [data_dir / "complaints" / "CASE-01.json", data_dir / "complaints" / "CASE-02.json"],
             "complaint", user)
    return cid


def add_demo_batch2(case_id: int, user: dict, data_dir: Path):
    _copy_in(case_id, sorted(p for p in (data_dir / "statements" / "ring1_batch2").glob("*")
                             if p.suffix.lower() in SUPPORTED), "statement", user)
    _copy_in(case_id, [data_dir / "complaints" / "CASE-03.json"], "complaint", user)


def reset_all():
    """Danger: wipes the app database and all saved cases (used by tests)."""
    shutil.rmtree(home(), ignore_errors=True)
