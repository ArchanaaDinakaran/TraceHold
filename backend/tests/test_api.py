"""API: demo flow, access rules, security controls, evidence handling, link review, formats, audit."""
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.samples import MULE1, MULE2, VICTIM, _csv, three_banks

PW = "tracehold-demo"


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    import backend.security as security
    from backend import service
    from backend.config import get_settings
    from backend.db import reset_engine

    monkeypatch.setattr(security, "PBKDF2_ROUNDS", 1000)      # fast hashing in tests only
    clients = []

    def make(demo=True, **env):
        monkeypatch.setenv("TRACEHOLD_DATA_DIR", str(tmp_path / "server"))
        monkeypatch.setenv("TRACEHOLD_DEMO_MODE", "1" if demo else "0")
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("TRACEHOLD_SECRET_KEY", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        reset_engine()
        service._cases.clear()
        service._plans.clear()
        security.login_throttle.reset()
        from backend.main import app
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    reset_engine()
    get_settings.cache_clear()


def login(c, user="officer", pw=PW):
    r = c.post("/api/auth/login", data={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def upload(c, h, cid, paths):
    files = [("files", (Path(p).name, Path(p).read_bytes())) for p in paths]
    return c.post(f"/api/cases/{cid}/statements", headers=h, files=files).json()


def real_case(c, h, tmp_path):
    files, complaint = three_banks(tmp_path)
    cid = c.post("/api/cases", headers=h, json={"title": "Real-layout case"}).json()["id"]
    res = upload(c, h, cid, files)
    assert [r["result"] for r in res] == ["added"] * 3, res
    comp = json.loads(Path(complaint).read_text(encoding="utf-8"))
    r = c.post(f"/api/cases/{cid}/complaints", headers=h,
               json={k: comp[k] for k in ("victim_account", "complaint_ts", "fraud_transactions")})
    assert r.status_code == 201, r.text
    return cid


# ------------------------------------------------------------------ configuration
def test_production_requires_a_secret_key(monkeypatch):
    from backend.config import ConfigError, Settings
    monkeypatch.setenv("TRACEHOLD_DEMO_MODE", "0")
    monkeypatch.delenv("TRACEHOLD_SECRET_KEY", raising=False)
    with pytest.raises(ConfigError, match="TRACEHOLD_SECRET_KEY"):
        Settings()
    monkeypatch.setenv("TRACEHOLD_SECRET_KEY", "short")
    with pytest.raises(ConfigError, match="at least 32"):
        Settings()
    monkeypatch.delenv("TRACEHOLD_DEMO_MODE")              # default is production, not demo
    monkeypatch.setenv("TRACEHOLD_SECRET_KEY", "x" * 40)
    assert Settings().demo_mode is False


def test_production_mode_has_no_demo_accounts_or_demo_cases(make_client):
    c = make_client(demo=False, TRACEHOLD_SECRET_KEY="k" * 40, TRACEHOLD_ADMIN_USER="chief",
                    TRACEHOLD_ADMIN_PASSWORD="Strong-admin-pass-2026")
    assert c.get("/api/health").json()["demo_mode"] is False
    assert c.post("/api/auth/login", data={"username": "officer", "password": PW}).status_code == 401
    h = login(c, "chief", "Strong-admin-pass-2026")
    r = c.post("/api/users", headers=h, json={"username": "io1", "full_name": "IO One", "role": "officer",
                                              "password": "Another-strong-1", "station": "PS North"})
    assert r.status_code == 201
    h2 = login(c, "io1", "Another-strong-1")
    assert c.post("/api/cases/demo", headers=h2).status_code == 404


# ------------------------------------------------------------------ the demo case through the API
def test_demo_flow_end_to_end(make_client):
    c = make_client()
    h = login(c)
    cid = c.post("/api/cases/demo", headers=h).json()["id"]
    p = c.get(f"/api/cases/{cid}/plan?as_of=golden", headers=h).json()
    assert p["summary"]["accounts_to_lien"] == 9 and p["summary"]["holdable_now"] == pytest.approx(171776.1, abs=1)
    assert c.post(f"/api/cases/{cid}/demo-batch2", headers=h).status_code == 200
    p = c.get(f"/api/cases/{cid}/plan", headers=h).json()
    assert p["summary"]["accounts_to_lien"] == 17 and abs(p["summary"]["conservation_gap"]) < 1
    for ep in ("timeline", "evidence", "graph", "delay-curves", "detections", "links"):
        assert c.get(f"/api/cases/{cid}/{ep}", headers=h).status_code == 200, ep
    r = c.post(f"/api/cases/{cid}/reports", headers=h)
    assert r.status_code == 201 and "manifest.json" in r.json()["files"]
    rid = r.json()["report_id"]
    m = c.get(f"/api/cases/{cid}/reports/{rid}/manifest.json", headers=h).json()
    assert len(m["inputs"]) == 20 and m["audit"]["intact"] and m["case_ref"] == f"TH-{cid:04d}"
    assert m["summary"]["accounts_to_lien"] == 17 and "case_report.pdf" in m["outputs"]
    a = c.get(f"/api/cases/{cid}/audit", headers=h).json()
    assert a["intact"] and a["head_signature"]
    actions = [e["action"] for e in a["entries"]]
    assert actions.count("UPLOAD") == 20 and "REPORT" in actions and "ANALYSE" in actions


# ------------------------------------------------------------------ access control
def test_case_visibility_by_role_and_station(make_client):
    c = make_client()
    officer = login(c)
    cid = c.post("/api/cases", headers=officer, json={"title": "Officer case"}).json()["id"]
    other = login(c, "officer2")
    cid2 = c.post("/api/cases", headers=other, json={"title": "Other station case"}).json()["id"]
    assert c.get(f"/api/cases/{cid}", headers=other).status_code == 404        # not 403: existence hidden
    assert c.get(f"/api/cases/{cid}", headers=login(c, "supervisor")).status_code == 200   # state level
    admin = login(c, "admin")
    assert c.get(f"/api/cases/{cid}", headers=admin).status_code == 403       # admins manage users only
    r = c.post("/api/users", headers=admin, json={"username": "sp_other", "full_name": "SP Other",
                                                  "role": "supervisor", "password": "Station-super-99",
                                                  "station": "Another PS (demo)"})
    assert r.status_code == 201
    sp = login(c, "sp_other", "Station-super-99")
    assert c.get(f"/api/cases/{cid}", headers=sp).status_code == 404
    assert c.get(f"/api/cases/{cid2}", headers=sp).status_code == 200
    assert [x["id"] for x in c.get("/api/cases", headers=sp).json()] == [cid2]
    # a supervisor can only add officers, to their own station
    r = c.post("/api/users", headers=sp, json={"username": "x_admin", "full_name": "X Admin", "role": "admin",
                                               "password": "Station-super-99x"})
    assert r.status_code == 403


def test_login_is_throttled_after_repeated_failures(make_client):
    c = make_client()
    for _ in range(5):
        assert c.post("/api/auth/login", data={"username": "officer", "password": "wrong"}).status_code == 401
    r = c.post("/api/auth/login", data={"username": "officer", "password": PW})
    assert r.status_code == 429                          # locked even with the right password


def test_password_change_signs_out_old_sessions(make_client):
    c = make_client()
    h = login(c)
    weak = c.post("/api/auth/change-password", headers=h, json={"current_password": PW, "new_password": "short1"})
    assert weak.status_code == 400
    r = c.post("/api/auth/change-password", headers=h,
               json={"current_password": PW, "new_password": "A-much-better-pass-7"})
    assert r.status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).status_code == 200


def test_deactivated_user_is_signed_out(make_client):
    c = make_client()
    h = login(c, "officer2")
    admin = login(c, "admin")
    uid = next(u["id"] for u in c.get("/api/users", headers=admin).json() if u["username"] == "officer2")
    assert c.post(f"/api/users/{uid}/deactivate", headers=admin).status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401


# ------------------------------------------------------------------ evidence handling
def test_upload_limits_and_soft_delete(make_client, tmp_path):
    c = make_client(TRACEHOLD_MAX_UPLOAD_MB="1", TRACEHOLD_MAX_UNZIPPED_MB="2")
    h = login(c)
    cid = c.post("/api/cases", headers=h, json={"title": "Upload rules"}).json()["id"]
    big = tmp_path / "big.csv"
    big.write_bytes(b"x" * (1024 * 1024 + 10))
    assert upload(c, h, cid, [big])[0]["result"] == "rejected"
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    assert upload(c, h, cid, [txt])[0]["result"] == "rejected"
    bomb = tmp_path / "bomb.xlsx"
    import zipfile
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/huge.xml", b"0" * (3 * 1024 * 1024))
    r = upload(c, h, cid, [bomb])[0]
    assert r["result"] == "rejected" and "expands" in r["reason"]

    files, _ = three_banks(tmp_path)
    added = upload(c, h, cid, files[:1])[0]
    assert added["result"] == "added" and "dates without times" in added["warning"]
    assert upload(c, h, cid, files[:1])[0]["result"] == "duplicate"
    fid = added["file"]["id"]
    assert c.delete(f"/api/cases/{cid}/statements/{fid}", headers=h).json()["kept_on_disk"] is True
    assert c.get(f"/api/cases/{cid}", headers=h).json()["statements"] == 0
    # the evidence is still there and still downloadable, byte for byte
    d = c.get(f"/api/cases/{cid}/statements/{fid}/download", headers=h)
    assert d.status_code == 200 and d.content == Path(files[0]).read_bytes()
    listed = c.get(f"/api/cases/{cid}/statements?include_removed=true", headers=h).json()
    assert listed[0]["removed"] and listed[0]["removed_by"] == "officer"
    assert upload(c, h, cid, files[:1])[0]["result"] == "restored"
    actions = [e["action"] for e in c.get(f"/api/cases/{cid}/audit", headers=h).json()["entries"]]
    assert actions[-3:] == ["REMOVE_FILE", "DOWNLOAD", "RESTORE_FILE"]


def test_audit_tampering_is_detected(make_client, tmp_path):
    c = make_client()
    h = login(c)
    cid = c.post("/api/cases", headers=h, json={"title": "Tamper test"}).json()["id"]
    c.patch(f"/api/cases/{cid}", headers=h, json={"status": "Under review"})
    before = c.get(f"/api/cases/{cid}/audit", headers=h).json()
    assert before["intact"] and before["verified_entries"] == 2
    db = sqlite3.connect(tmp_path / "server" / "tracehold.db")
    db.execute("UPDATE audit_entries SET details=? WHERE case_id=? AND seq=1", ('{"title": "edited"}', cid))
    db.commit()
    db.close()
    after = c.get(f"/api/cases/{cid}/audit", headers=h).json()
    assert after["intact"] is False and after["head_signature"] != before["head_signature"]


# ------------------------------------------------------------------ real layouts, link review
def test_real_bank_layouts_traced_and_links_reviewed(make_client, tmp_path):
    c = make_client()
    h = login(c)
    cid = real_case(c, h, tmp_path)
    ev = c.get(f"/api/cases/{cid}/evidence", headers=h).json()
    assert {s["bank_name"] for s in ev["statements"]} == {"State Bank of India", "HDFC Bank", "ICICI Bank"}
    assert all(s["reconciled"] for s in ev["statements"]) and len(ev["reversals_netted"]) == 1
    plan = c.get(f"/api/cases/{cid}/plan", headers=h).json()
    assert {lien["account"] for lien in plan["liens"]} == {MULE1, MULE2}
    links = c.get(f"/api/cases/{cid}/links", headers=h).json()["links"]
    assert {(x["debit"]["account"], x["credit"]["account"]) for x in links} == {(VICTIM, MULE1), (MULE1, MULE2)}
    second = next(x for x in links if x["credit"]["account"] == MULE2)
    body = {"debit_uid": second["debit"]["uid"], "credit_uid": second["credit"]["uid"], "decision": "rejected",
            "note": "IMPS ref belongs to a different transfer per bank reply"}
    assert c.post(f"/api/cases/{cid}/links/decisions", headers=h, json=body).status_code == 200
    plan = c.get(f"/api/cases/{cid}/plan", headers=h).json()
    assert {lien["account"] for lien in plan["liens"]} == {MULE1}       # no link, no traced money, no hold
    assert len(c.get(f"/api/cases/{cid}/links", headers=h).json()["rejected"]) == 1
    assert c.post(f"/api/cases/{cid}/links/decisions", headers=h, json={**body, "decision": "undo"}).status_code == 200
    plan = c.get(f"/api/cases/{cid}/plan", headers=h).json()
    assert {lien["account"] for lien in plan["liens"]} == {MULE1, MULE2}
    actions = [e["action"] for e in c.get(f"/api/cases/{cid}/audit", headers=h).json()["entries"]]
    assert "LINK_REJECTED" in actions and "LINK_UNDO" in actions
    # a link must join a debit to a credit of the same amount in different accounts
    bad = {**body, "decision": "confirmed", "credit_uid": second["debit"]["uid"]}
    assert c.post(f"/api/cases/{cid}/links/decisions", headers=h, json=bad).status_code == 400
    r = c.post(f"/api/cases/{cid}/reports", headers=h)
    assert r.status_code == 201
    csv_text = c.get(f"/api/cases/{cid}/reports/{r.json()['report_id']}/hold_plan.csv", headers=h).text
    assert MULE1 in csv_text and "HDFC" in csv_text


def test_statement_format_preview_and_mapping(make_client, tmp_path):
    c = make_client()
    h = login(c)
    odd = _csv(tmp_path / "coop_998877665544.csv", [
        ["A/c 998877665544"], [], ["Tran Dt", "Remarks", "Out", "In", "Bal"],
        ["03.11.2026", "UPI/629312121212/x@ybl", "100.00", "", "900.00"]])
    files = {"file": (odd.name, odd.read_bytes())}
    pv = c.post("/api/formats/preview", headers=h, files=files).json()
    assert pv["parsed"] is None and "Could not find the transaction table" in pv["parse_problem"]
    fmt = {"name": "Coop bank v1", "bank": "COOP", "date_format": "%d.%m.%Y",
           "columns": {"date": "Tran Dt", "narration": "Remarks", "debit": "Out", "credit": "In", "balance": "Bal"}}
    assert c.post("/api/formats", headers=h, json=fmt).status_code == 403          # officers cannot add formats
    sup = login(c, "supervisor")
    assert c.post("/api/formats", headers=sup, json={**fmt, "columns": {"date": "Tran Dt"}}).status_code == 400
    assert c.post("/api/formats", headers=sup, json=fmt).status_code == 201
    pv = c.post("/api/formats/preview", headers=h, files=files).json()
    assert pv["parsed"]["layout"] == "Coop bank v1" and pv["parsed"]["reconciled"]


def test_security_headers_and_no_caching_of_case_data(make_client):
    c = make_client()
    h = login(c)
    r = c.get("/api/cases", headers=h)
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Cache-Control"] == "no-store"
