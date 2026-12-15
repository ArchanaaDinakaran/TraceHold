"""Passwords (salted PBKDF2-SHA256), JWT access tokens with revocation, login throttling,
and role- and station-based access rules."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Case, User, get_db

ROLES = ("officer", "supervisor", "admin", "bank")
PBKDF2_ROUNDS = 600_000          # OWASP 2023 guidance for PBKDF2-HMAC-SHA256
oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def hash_password(password: str, salt: str | None = None, rounds: int | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    rounds = rounds or PBKDF2_ROUNDS
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), rounds).hex()
    return salt, f"pbkdf2${rounds}${h}"


def check_password(user: User, password: str) -> bool:
    stored = user.pw_hash
    if stored.startswith("pbkdf2$"):
        _, rounds, _h = stored.split("$", 2)
        return hmac.compare_digest(stored, hash_password(password, user.salt, int(rounds))[1])
    # hashes from v0.3 (200k rounds, bare hex)
    legacy = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(user.salt), 200_000).hex()
    return hmac.compare_digest(stored, legacy)


def validate_password_strength(password: str, username: str = ""):
    problems = []
    if len(password) < 12:
        problems.append("at least 12 characters")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        problems.append("letters and digits")
    if username and username.lower() in password.lower():
        problems.append("not containing the username")
    if password.lower() in ("tracehold-demo", "password1234", "123456789012"):
        problems.append("not a known/demo password")
    if problems:
        raise HTTPException(400, "Password must have " + ", ".join(problems) + ".")


def create_user(db: Session, username: str, full_name: str, role: str, password: str,
                bank_code: str | None = None, station: str | None = None) -> User:
    if role not in ROLES:
        raise HTTPException(400, f"Role must be one of {ROLES}.")
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, "Username already exists.")
    salt, h = hash_password(password)
    u = User(username=username, full_name=full_name, role=role, salt=salt, pw_hash=h, bank_code=bank_code,
             station=station or None)
    db.add(u)
    db.commit()
    return u


def create_token(user: User) -> str:
    s = get_settings()
    payload = {"sub": user.username, "role": user.role, "tv": user.token_version or 0,
               "iat": datetime.now(timezone.utc),
               "exp": datetime.now(timezone.utc) + timedelta(minutes=s.token_minutes)}
    return jwt.encode(payload, s.secret_key, algorithm="HS256")


def current_user(token: str = Depends(oauth2), db: Session = Depends(get_db)) -> User:
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in or session expired.",
                                 headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise unauthorized
    user = db.scalar(select(User).where(User.username == payload.get("sub")))
    if not user or not user.active or payload.get("tv", 0) != (user.token_version or 0):
        raise unauthorized
    return user


def require_roles(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "Your role cannot do this.")
        return user
    return dep


# Case data is for investigators only. Admins manage accounts; they do not read case evidence.
INVESTIGATORS = ("officer", "supervisor")


def can_see_case(user: User, case: Case) -> bool:
    if user.role == "officer":
        return case.owner_id == user.id
    if user.role == "supervisor":
        return not user.station or (case.owner.station or "") == user.station
    return False


def get_case_for(user: User, db: Session, case_id: int) -> Case:
    case = db.get(Case, case_id)
    if not case or user.role not in INVESTIGATORS or not can_see_case(user, case):
        raise HTTPException(404, "Case not found.")     # 404, not 403: don't reveal that it exists
    return case


# ------------------------------------------------------------------ login throttling
class LoginThrottle:
    """Locks a username (and, separately, a client address) after repeated failed sign-ins.
    In-process: with several API processes, put a shared limiter (e.g. at the reverse proxy) in front."""

    def __init__(self):
        self._fail: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, window: float) -> list[float]:
        now = time.monotonic()
        hits = [t for t in self._fail.get(key, []) if now - t < window]
        self._fail[key] = hits
        return hits

    def check(self, *keys: str):
        s = get_settings()
        window = s.login_lock_minutes * 60
        with self._lock:
            for k in keys:
                limit = s.login_max_failures * (4 if k.startswith("ip:") else 1)
                if len(self._recent(k, window)) >= limit:
                    raise HTTPException(429, f"Too many failed sign-ins. Try again in {s.login_lock_minutes} minutes.")

    def fail(self, *keys: str):
        with self._lock:
            for k in keys:
                self._fail.setdefault(k, []).append(time.monotonic())

    def clear(self, key: str):
        with self._lock:
            self._fail.pop(key, None)

    def reset(self):
        with self._lock:
            self._fail.clear()


login_throttle = LoginThrottle()
