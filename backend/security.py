"""Passwords (salted PBKDF2-SHA256), JWT access tokens, and role-based access dependencies."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Case, User, get_db

ROLES = ("officer", "supervisor", "admin", "bank")
PBKDF2_ROUNDS = 200_000
oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()
    return salt, h


def check_password(user: User, password: str) -> bool:
    return hmac.compare_digest(user.pw_hash, hash_password(password, user.salt)[1])


def validate_password_strength(password: str):
    if len(password) < 10:
        raise HTTPException(400, "Password must be at least 10 characters.")


def create_user(db: Session, username: str, full_name: str, role: str, password: str,
                bank_code: str | None = None) -> User:
    if role not in ROLES:
        raise HTTPException(400, f"Role must be one of {ROLES}.")
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, "Username already exists.")
    salt, h = hash_password(password)
    u = User(username=username, full_name=full_name, role=role, salt=salt, pw_hash=h, bank_code=bank_code)
    db.add(u)
    db.commit()
    return u


def create_token(user: User) -> str:
    s = get_settings()
    payload = {"sub": user.username, "role": user.role,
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
    if not user or not user.active:
        raise unauthorized
    return user


def require_roles(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "Your role cannot do this.")
        return user
    return dep


INVESTIGATORS = ("officer", "supervisor", "admin")


def can_see_case(user: User, case: Case) -> bool:
    return user.role in ("supervisor", "admin") or case.owner_id == user.id


def get_case_for(user: User, db: Session, case_id: int) -> Case:
    case = db.get(Case, case_id)
    if not case or user.role not in INVESTIGATORS or not can_see_case(user, case):
        raise HTTPException(404, "Case not found.")     # 404, not 403: don't reveal that it exists
    return case
