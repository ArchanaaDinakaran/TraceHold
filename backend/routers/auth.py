"""Sign-in, current user, password change, user management."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import User, get_db
from ..config import get_settings
from ..security import (ROLES, check_password, create_token, create_user, hash_password, login_throttle,
                        require_roles, signed_in_user, totp_new_secret, totp_uri, totp_verify,
                        validate_password_strength)

router = APIRouter(prefix="/api", tags=["auth & users"])


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role, "station": u.station,
            "bank_code": u.bank_code, "active": u.active, "two_factor": bool(u.totp_secret),
            "two_factor_required": u.role in get_settings().require_2fa_roles}


@router.post("/auth/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), otp: str | None = Form(None),
          db: Session = Depends(get_db)):
    """Password, then (if the account has two-factor sign-in) the 6-digit code from the authenticator app."""
    name = form.username.strip()
    keys = (f"user:{name.lower()}", f"ip:{request.client.host if request.client else '?'}")
    login_throttle.check(*keys)
    u = db.scalar(select(User).where(User.username == name))
    if not u or not u.active or not check_password(u, form.password):
        login_throttle.fail(*keys)
        raise HTTPException(401, "Wrong username or password.")
    mfa = False
    if u.totp_secret:
        if not otp:
            raise HTTPException(401, "Two-factor code required.", headers={"X-TraceHold-OTP": "required"})
        step = totp_verify(u.totp_secret, otp, u.totp_last_step)
        if step is None:
            login_throttle.fail(*keys)
            raise HTTPException(401, "Wrong or expired two-factor code.")
        u.totp_last_step = step
        db.commit()
        mfa = True
    login_throttle.clear(keys[0])
    out = {"access_token": create_token(u, mfa), "token_type": "bearer", "user": user_out(u)}
    if u.role in get_settings().require_2fa_roles and not mfa:
        out["next_step"] = "Two-factor sign-in is required for your role: POST /api/auth/2fa/setup"
    return out


@router.get("/auth/me")
def me(user: User = Depends(signed_in_user)):
    return user_out(user)


class OtpCode(BaseModel):
    code: str = Field(min_length=6, max_length=8)


class OtpDisable(BaseModel):
    password: str
    code: str = Field(min_length=6, max_length=8)


@router.post("/auth/2fa/setup")
def two_factor_setup(user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    """Start enrolment: returns a secret and an otpauth:// link (show it as a QR code for the
    authenticator app). Nothing changes until the first code is confirmed with /auth/2fa/enable."""
    if user.totp_secret:
        raise HTTPException(409, "Two-factor sign-in is already on. Turn it off first to re-enrol.")
    u = db.get(User, user.id)
    u.totp_pending = totp_new_secret()
    db.commit()
    return {"secret": u.totp_pending, "otpauth_uri": totp_uri(u.totp_pending, u.username)}


@router.post("/auth/2fa/enable")
def two_factor_enable(body: OtpCode, user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if not u.totp_pending:
        raise HTTPException(400, "Start with /api/auth/2fa/setup.")
    step = totp_verify(u.totp_pending, body.code, None)
    if step is None:
        raise HTTPException(400, "That code does not match. Check the phone's clock and try the next code.")
    u.totp_secret, u.totp_pending, u.totp_last_step = u.totp_pending, None, step
    u.token_version = (u.token_version or 0) + 1        # older sessions (without the second factor) end
    db.commit()
    return {"ok": True, "access_token": create_token(u, mfa=True), "token_type": "bearer", "user": user_out(u)}


@router.post("/auth/2fa/disable")
def two_factor_disable(body: OtpDisable, user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if not u.totp_secret:
        raise HTTPException(400, "Two-factor sign-in is not on.")
    if u.role in get_settings().require_2fa_roles:
        raise HTTPException(403, "Your role requires two-factor sign-in.")
    step = totp_verify(u.totp_secret, body.code, u.totp_last_step)
    if not check_password(u, body.password) or step is None:
        raise HTTPException(400, "Password or code is wrong.")
    u.totp_secret, u.totp_last_step = None, None
    u.token_version = (u.token_version or 0) + 1
    db.commit()
    return {"ok": True, "access_token": create_token(u), "token_type": "bearer"}


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@router.post("/auth/change-password")
def change_password(body: PasswordChange, user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    if not check_password(user, body.current_password):
        raise HTTPException(400, "Current password is wrong.")
    validate_password_strength(body.new_password, user.username)
    u = db.get(User, user.id)
    u.salt, u.pw_hash = hash_password(body.new_password)
    u.token_version = (u.token_version or 0) + 1        # signs out every existing session
    db.commit()
    return {"ok": True, "access_token": create_token(u, mfa=bool(u.totp_secret)), "token_type": "bearer"}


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


@router.post("/users/{user_id}/reset-2fa")
def reset_two_factor(user_id: int, user: User = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    """Lost phone: an admin clears the second factor; the user enrols again at next sign-in."""
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    u.totp_secret, u.totp_pending, u.totp_last_step = None, None, None
    u.token_version = (u.token_version or 0) + 1
    db.commit()
    return user_out(u)
