"""Core guarantees: parsing, reconciliation, resolution accuracy, conservation,
tracing-rule properties, audit-chain tamper detection, and the min-cut formulation."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracehold.generator import build_default_world  # noqa: E402
from tracehold.ingest import AuditLog  # noqa: E402
from tracehold.pipeline import load_case, plan_case  # noqa: E402
from tracehold.trace import RULES, CleanFirstPool, FifoPool, ProportionalPool, TaintFirstPool, trace  # noqa: E402


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    w = build_default_world(seed=11, out_dir=d)
    return w, d


@pytest.fixture(scope="session")
def case(world, tmp_path_factory):
    w, d = world
    comps = [d / "complaints" / f"CASE-0{i}.json" for i in (1, 2, 3)]
    return load_case([d / "statements" / "ring1_batch1", d / "statements" / "ring1_batch2"], comps,
                     tmp_path_factory.mktemp("a") / "audit.jsonl")


def test_every_statement_reconciles(case):
    assert case.stmts and all(s.recon["passed"] for s in case.stmts.values())


def test_all_fraud_transactions_found(case):
    assert len(case.seeds) == sum(len(c["fraud_transactions"]) for c in case.complaints)


def test_resolution_matches_ground_truth(world, case):
    w, _ = world
    led = {r["ref"]: (r["src"], r["dst"]) for r in w.ledger if r["ref"]}
    known = set(case.stmts)
    truth = {ref for ref, (s, d) in led.items() if s in known and d in known}
    rows = case.txns.set_index("uid")
    found = 0
    for p in case.res.pairs.itertuples():
        refs = [r for r in (rows.loc[p.debit_uid].ref, rows.loc[p.credit_uid].ref) if isinstance(r, str)]
        full = max(refs, key=len)
        match = [k for k in truth if k.endswith(full)]
        assert match, f"pair {p.src}->{p.dst} has no ground-truth transfer"
        assert led[match[0]] == (p.src, p.dst)
        found += 1
    assert found == len(truth), f"recall {found}/{len(truth)}"


@pytest.mark.parametrize("rule", RULES)
def test_victim_money_is_conserved(case, rule):
    r = trace(case.events, case.stmts, case.seeds, rule, victims=case.victims)
    assert abs(r.conservation_gap(case.victims)) < 1.0
    assert not r.mismatches
    # Held victim money can never exceed the account balance.
    for a, comp in r.holdings.items():
        assert sum(comp.values()) <= r.balances[a] + 0.01


def test_rule_semantics_on_toy_account():
    """Deposit 100 tainted, then 100 clean, then spend 120."""
    out = {}
    for name, P in (("fifo", FifoPool), ("prop", ProportionalPool), ("libr", CleanFirstPool), ("tf", TaintFirstPool)):
        p = P(0)
        p.credit({"V": 100})
        p.credit({"clean": 100})
        p.debit(120)
        out[name] = sum(p.taint().values())
    assert out["fifo"] == pytest.approx(0)       # oldest (tainted) left first
    assert out["prop"] == pytest.approx(40)      # 50% tainted mix
    assert out["libr"] == pytest.approx(80)      # clean spent first; capped by balance 80
    assert out["tf"] == pytest.approx(0)
    # LIBR: later clean deposits never refill the claim.
    p = CleanFirstPool(0)
    p.credit({"V": 100})
    p.debit(90)          # balance dips to 10 -> claim capped at 10
    p.credit({"clean": 500})
    assert sum(p.taint().values()) == pytest.approx(10)


def test_audit_chain_detects_tampering(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    for i in range(5):
        log.append("X", {"i": i}, "t")
    assert log.verify() == (True, 5)
    lines = (tmp_path / "a.jsonl").read_text(encoding="utf-8").splitlines()
    e = json.loads(lines[2])
    e["details"]["i"] = 99
    lines[2] = json.dumps(e)
    (tmp_path / "a.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert log.verify()[0] is False


def test_plan_protects_businesses_and_cuts_by_cost(case):
    p = plan_case(case, as_of=None)
    guarded = p.liens[p.liens.business_guard]
    assert len(guarded) >= 1 and guarded.action.str.contains("Do NOT debit-freeze").all()
    det = case.det.set_index("account")
    for a in p.cut["accounts"]:
        assert not (a in det.index and det.loc[a].business_guard), "cut must avoid protected businesses"
    assert p.summary["conservation_gap"] == pytest.approx(0, abs=1)


def test_min_cut_prefers_chokepoint():
    """3 holders all route through one collector -> cut = the collector (cost 1), not the 3 holders."""
    from tracehold.plan import _min_cut
    from tracehold.trace import TraceResult
    t = datetime(2026, 1, 1)
    ev = pd.DataFrame([{"ts": t + timedelta(minutes=i), "kind": k, "src": s, "dst": d, "amount": 1.0}
                       for i, (k, s, d) in enumerate([("X", "h1", "c"), ("X", "h2", "c"), ("X", "h3", "c"),
                                                      ("OUT", "c", "SINK:ATM:1")])])
    det = pd.DataFrame({"account": ["h1", "h2", "h3", "c"], "risk": ["HIGH"] * 4,
                        "business_guard": [False] * 4}).set_index("account")
    liens = pd.DataFrame({"account": ["h1", "h2", "h3"], "business_guard": [False] * 3})
    sel = TraceResult("p", None, {}, {}, {}, [], {}, {}, {})
    cut = _min_cut(ev, sel, det, {a: None for a in ["h1", "h2", "h3", "c"]}, set(), liens, True, None)
    assert cut["accounts"] == ["c"] and cut["cost"] == 1


def test_pdf_and_excel_statements_round_trip(world, case):
    """PDF (Kaveri) and Excel (Tamira) statements parse back exactly and reconcile."""
    w, _ = world
    kinds = {Path(s.path).suffix for s in case.stmts.values()}
    assert {".pdf", ".xlsx", ".csv"} <= kinds
    for s in case.stmts.values():
        if Path(s.path).suffix in (".pdf", ".xlsx"):
            a = w.accounts[s.account]
            truth = [r for r in w.ledger if a.acct in (r["src"], r["dst"])]
            assert s.recon["passed"] and s.recon["rows"] == len(truth)
            assert abs(s.opening_balance - a.opening_balance) < 0.01
            assert s.rows.amount.round(2).tolist() == [round(r["amount"], 2) for r in truth]


def test_unsupported_file_gives_clear_error(tmp_path):
    from tracehold.ingest import parse_statement
    f = tmp_path / "statement.txt"
    f.write_text("hello", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported file type"):
        parse_statement(f)


@pytest.mark.parametrize("suffix", [".pdf", ".xlsx"])
def test_pdf_and_excel_statements_match_ground_truth(world, suffix):
    """Every row read back from a PDF / Excel statement equals the true ledger row."""
    from tracehold.ingest import parse_statement
    w, d = world
    files = sorted((d / "statements").rglob(f"*{suffix}"))
    assert files, f"demo data should contain {suffix} statements"
    for f in files:
        st = parse_statement(f)
        assert st.recon["passed"], f.name
        truth = [r for r in w.ledger if st.account in (r["src"], r["dst"])]
        assert len(truth) == len(st.rows), f.name
        for r, t in zip(st.rows.itertuples(), truth):
            assert r.ts == t["ts"] and abs(r.amount - t["amount"]) < 0.005
            assert r.direction == ("D" if t["src"] == st.account else "C")


def test_plan_when_money_left_our_data_entirely(world, tmp_path):
    """Complaint whose payments went only to accounts we hold no statement for: no crash, one request."""
    from tracehold.pipeline import load_case, plan_case
    w, d = world
    c1 = json.loads((d / "complaints" / "CASE-01.json").read_text(encoding="utf-8"))
    victim = c1["victim_account"]
    vfile = next(p for p in (d / "statements" / "ring1_batch1").glob(f"*_{victim}.*"))
    # only the victim's statement is loaded, so every recipient is unknown
    case = load_case([], [d / "complaints" / "CASE-01.json"], tmp_path / "a.jsonl", statement_paths=[vfile])
    p = plan_case(case, None)
    assert len(p.liens) == 0 and p.summary["holdable_now"] == 0
    assert p.summary["left_to_unknown_accounts"] == pytest.approx(c1_total(c1), abs=1)
    assert len(p.next_requests) >= 1


def c1_total(c):
    return sum(f["amount"] for f in c["fraud_transactions"])
