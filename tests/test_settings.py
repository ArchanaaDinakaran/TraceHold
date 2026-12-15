"""Nothing is buried in code: every tunable value has a reason, and the docs match the code."""
import json
from pathlib import Path

from tracehold import settings

ROOT = Path(__file__).resolve().parents[1]


def test_every_setting_has_a_reason():
    missing = [r["key"] for r in settings.table() if not r["why"] or r["kind"] not in
               ("LAW", "PAYMENTS", "HEURISTIC", "ENGINEERING")]
    assert not missing, f"settings without a reason: {missing}"


def test_settings_doc_is_current():
    import importlib.util
    spec = importlib.util.spec_from_file_location("doc", ROOT / "scripts" / "write_settings_doc.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert (ROOT / "docs" / "SETTINGS.md").read_text(encoding="utf-8") == mod.render(), \
        "run: python scripts/write_settings_doc.py"


def test_override_file_changes_behaviour(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"timeline": {"golden_hour_min": 45}, "detect": {"high_score": 6}}))
    monkeypatch.setenv("TRACEHOLD_CONFIG", str(cfg))
    try:
        s = settings.reload()
        assert s["timeline"]["golden_hour_min"] == 45 and s["detect"]["high_score"] == 6
        assert s["detect"]["medium_score"] == 3            # untouched keys keep their defaults
    finally:
        monkeypatch.delenv("TRACEHOLD_CONFIG")
        settings.reload()


def test_reference_data_is_data_not_code():
    banks = settings.reference("banks_india")
    assert banks["ifsc_prefix_to_bank"]["codes"]["SBIN"] == "State Bank of India"
    assert settings.get()["sink_vpas"]                     # cash-out list loads from the JSON file
