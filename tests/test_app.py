"""Click through the real Streamlit app (headless): login, demo case, second batch, documents, audit."""
import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACEHOLD_HOME", str(tmp_path / "apphome"))


def _metric(at, label):
    for m in at.metric:
        if m.label.startswith(label):
            return m
    raise AssertionError(f"metric {label} not found")


def _login(at, user="officer", pw="tracehold-demo"):
    at.text_input[0].input(user)
    at.text_input[1].input(pw)
    at.button[0].click().run()


def test_wrong_password_is_rejected():
    at = AppTest.from_file(APP, default_timeout=180).run()
    _login(at, pw="nope")
    assert any("Wrong username or password" in e.value for e in at.error)
    assert "user" not in at.session_state


def test_demo_flow_end_to_end():
    at = AppTest.from_file(APP, default_timeout=240).run()
    assert not at.exception
    _login(at)
    assert not at.exception, at.exception
    at.button(key="create_demo").click().run()
    assert not at.exception, at.exception
    assert _metric(at, "Holdable now").delta == "9 accounts"
    assert "balanced" in _metric(at, "Conservation check").value
    assert _metric(at, "Statements ingested").value == "12"
    # requested statements arrive (includes PDF and Excel files)
    at.button(key="load_b2").click().run()
    assert not at.exception, at.exception
    assert _metric(at, "Holdable now").delta == "17 accounts"
    assert _metric(at, "Moved beyond our data").delta == "0 to request"
    # documents
    at.button(key="gen").click().run()
    assert not at.exception, at.exception
    assert (Path(at.session_state.report_dir) / "case_report.pdf").exists()
    assert any("INTACT" in s.value for s in at.success)
    # the case is saved: back to the list and it is there
    at.button(key="back").click().run()
    assert not at.exception, at.exception
    assert at.dataframe[0].value.shape[0] == 1


def test_supervisor_sees_officer_cases():
    at = AppTest.from_file(APP, default_timeout=240).run()
    _login(at)
    at.button(key="create_demo").click().run()
    at2 = AppTest.from_file(APP, default_timeout=240).run()
    _login(at2, user="supervisor")
    assert at2.dataframe[0].value.shape[0] == 1
