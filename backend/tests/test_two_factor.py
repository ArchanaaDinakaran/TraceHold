"""Two-factor sign-in (TOTP) and database migrations."""
import sqlite3
import time

from backend.security import totp_code, totp_verify
from backend.tests.test_api import PW, login, make_client  # noqa: F401  (pytest fixture)


def code_now(secret, offset=0):
    return totp_code(secret, int(time.time() // 30) + offset)


def test_totp_matches_rfc6238_reference():
    # RFC 6238 appendix B, SHA-1 secret "12345678901234567890", T = 59 s -> 94287082 (8 digits); 6 digits: 287082
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp_code(secret, 59 // 30) == "287082"
    assert totp_verify(secret, "287082", None, now=59) == 1
    assert totp_verify(secret, "287082", 1, now=59) is None          # same step again: replay refused


def test_enrol_login_and_replay(make_client):
    c = make_client()
    h = login(c)
    s = c.post("/api/auth/2fa/setup", headers=h).json()
    assert s["otpauth_uri"].startswith("otpauth://totp/TraceHold:officer?secret=")
    assert c.post("/api/auth/2fa/enable", headers=h, json={"code": "000000"}).status_code == 400
    r = c.post("/api/auth/2fa/enable", headers=h, json={"code": code_now(s["secret"])})
    assert r.status_code == 200 and r.json()["user"]["two_factor"]
    assert c.get("/api/auth/me", headers=h).status_code == 401           # old session ended on enrolment

    r = c.post("/api/auth/login", data={"username": "officer", "password": PW})
    assert r.status_code == 401 and r.headers.get("X-TraceHold-OTP") == "required"
    assert c.post("/api/auth/login", data={"username": "officer", "password": PW, "otp": "123456"}).status_code == 401
    nxt = code_now(s["secret"], 1)
    ok = c.post("/api/auth/login", data={"username": "officer", "password": PW, "otp": nxt})
    assert ok.status_code == 200
    again = c.post("/api/auth/login", data={"username": "officer", "password": PW, "otp": nxt})
    assert again.status_code == 401                                       # a used code cannot be replayed


def test_role_requires_second_factor_and_admin_reset(make_client):
    c = make_client(TRACEHOLD_REQUIRE_2FA="supervisor,admin")
    sup = login(c, "supervisor")
    assert c.get("/api/cases", headers=sup).status_code == 403             # signed in, but not past 2FA yet
    assert c.get("/api/auth/me", headers=sup).json()["two_factor_required"]
    s = c.post("/api/auth/2fa/setup", headers=sup).json()
    tok = c.post("/api/auth/2fa/enable", headers=sup, json={"code": code_now(s["secret"])}).json()["access_token"]
    assert c.get("/api/cases", headers={"Authorization": f"Bearer {tok}"}).status_code == 200

    # an officer is not in the required roles and keeps working without a second factor
    assert c.get("/api/cases", headers=login(c, "officer")).status_code == 200

    # lost phone: admin (who must use 2FA too) resets the supervisor's second factor
    adm = login(c, "admin")
    s2 = c.post("/api/auth/2fa/setup", headers=adm).json()
    adm_tok = c.post("/api/auth/2fa/enable", headers=adm, json={"code": code_now(s2["secret"])}).json()["access_token"]
    sup_id = next(u["id"] for u in c.get("/api/users", headers={"Authorization": f"Bearer {adm_tok}"}).json()
                  if u["username"] == "supervisor")
    r = c.post(f"/api/users/{sup_id}/reset-2fa", headers={"Authorization": f"Bearer {adm_tok}"})
    assert r.status_code == 200 and not r.json()["two_factor"]
    assert c.get("/api/cases", headers={"Authorization": f"Bearer {tok}"}).status_code == 401   # session ended


def test_database_from_before_migrations_is_upgraded(tmp_path, monkeypatch):
    """A database created by the old create_all (no alembic_version table) gets the new columns."""
    from sqlalchemy import create_engine, inspect

    from backend.config import get_settings
    from backend.db import migrate, reset_engine
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64), full_name VARCHAR(128), "
                "role VARCHAR(16), station VARCHAR(200), bank_code VARCHAR(8), salt VARCHAR(64), "
                "pw_hash VARCHAR(128), active BOOLEAN, token_version INTEGER, created_at DATETIME)")
    con.execute("INSERT INTO users (username, full_name, role, salt, pw_hash, active, token_version) "
                "VALUES ('io1', 'Old Officer', 'officer', 's', 'h', 1, 0)")
    con.commit(); con.close()
    eng = create_engine(f"sqlite:///{db}")
    migrate(eng)
    cols = {c["name"] for c in inspect(eng).get_columns("users")}
    assert {"totp_secret", "totp_pending", "totp_last_step"} <= cols
    with eng.connect() as conn:
        assert conn.exec_driver_sql("SELECT username FROM users").scalar() == "io1"      # data kept
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "0002"
    eng.dispose()
    reset_engine(); get_settings.cache_clear()
