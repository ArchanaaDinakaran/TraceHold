"""Sign-in, current user, password change, user management."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import User, get_db
from ..security import (ROLES, check_password, create_token, create_user, current_user, hash_password,
                        login_throttle, require_roles, validate_password_strength)

router = APIRouter(prefix="/api", tags=["auth & users"])


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role, "station": u.station,
            "bank_code": u.bank_code, "active": u.active}


@router.post("/auth/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    name = form.username.strip()
    keys = (f"user:{name.lower()}", f"ip:{request.client.host if request.client else '?'}")
    login_throttle.check(*keys)
    u = db.scalar(select(User).where(User.username == name))
    if not u or not u.active or not check_password(u, form.password):
        login_throttle.fail(*keys)
        raise HTTPException(401, "Wrong username or password.")
    login_throttle.clear(keys[0])
    return {"access_token": create_token(u), "token_type": "bearer", "user": user_out(u)}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return user_out(user)


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@router.post("/auth/change-password")
def change_password(body: PasswordChange, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not check_password(user, body.current_password):
        raise HTTPException(400, "Current password is wrong.")
    validate_password_strength(body.new_password, user.username)
    u = db.get(User, user.id)
    u.salt, u.pw_hash = hash_password(body.new_password)
    u.token_version = (u.token_version or 0) + 1        # signs out every existing session
    db.commit()
    return {"ok": True, "access_token": create_token(u), "token_type": "bearer"}


class NewUser(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    full_name: str = Field(min_length=2, max_length=128)
    role: str
    password: str
    station: str | None = Field(default=None, max_length=200)
    bank_code: str | None = None


@router.get("/users")
def list_users(user: User = Depends(require_roles("supervisor", "admin")), db: Session = Depends(get_db)):
    q = select(User).order_by(User.id)
    if user.role == "supervisor" and user.station:
        q = q.where(User.station == user.station)
    return [user_out(u) for u in db.scalars(q)]


@router.post("/users", status_code=201)
def add_user(body: NewUser, user: User = Depends(require_roles("supervisor", "admin")),
             db: Session = Depends(get_db)):
    if body.role not in ROLES:
        raise HTTPException(400, f"Role must be one of {ROLES}.")
    station = body.station
    if user.role == "supervisor":
        if body.role != "officer":
            raise HTTPException(403, "Supervisors can only create officers. Ask an admin for other roles.")
        if user.station:
            station = user.station                       # a station supervisor adds officers to their station
    if body.role == "bank" and not body.bank_code:
        raise HTTPException(400, "A bank user needs a bank_code.")
    validate_password_strength(body.password, body.username)
    return user_out(create_user(db, body.username, body.full_name, body.role, body.password, body.bank_code,
                                station))


@router.post("/users/{user_id}/deactivate")
def deactivate(user_id: int, user: User = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.id == user.id:
        raise HTTPException(400, "You cannot deactivate yourself.")
    u.active = False
    u.token_version = (u.token_version or 0) + 1
    db.commit()
    return user_out(u)
