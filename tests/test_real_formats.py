"""Real-world statement handling: layouts that are not hard-coded, real narration styles, date-only
statements, failed-payment reversals, reference matching across banks and officer decisions.

The three sample layouts below are modelled on common Indian bank exports (column names, date styles,
narration styles). They are written by hand for these tests; real exports vary, which is why the
parser works by column meaning and supports saved mappings.
"""
from pathlib import Path

import pandas as pd
import pytest

from tracehold import generic
from tracehold.ingest import parse_statement, read_lines
from tracehold.pipeline import load_case, plan_case
from tracehold.report import csv_safe

from tests.samples import ICIC_RRN as RRN2, MULE1, MULE2, RRN1, VICTIM, _csv, three_banks


@pytest.fixture()
def bank_files(tmp_path):
    return three_banks(tmp_path)


# ------------------------------------------------------------------ parsing
def test_real_layouts_parse_and_reconcile(bank_files):
    files, _ = bank_files
    sbi, hdfc, icici = (parse_statement(f) for f in files)
    for st in (sbi, hdfc, icici):
        assert st.recon["passed"], (st.account, st.recon)
        assert st.fmt == "auto"
    assert (sbi.account, sbi.bank, sbi.holder) == (VICTIM, "SBIN", "ASHA VICTIM")
    assert (hdfc.account, hdfc.bank, hdfc.opening_balance) == (MULE1, "HDFC", 1000.0)
    assert (icici.account, icici.bank, icici.holder) == (MULE2, "ICIC", "MULE TWO")
    assert sbi.opening_balance == 100000.0          # not printed: worked back from the first row
    assert sbi.date_only and hdfc.date_only and not icici.date_only
    assert icici.rows.ts.iloc[0] == pd.Timestamp("2026-10-21 11:02:10")


def test_narration_identifiers():
    n = generic.parse_narration(f"TO TRANSFER-UPI/DR/{RRN1}/MULE ONE/HDFC/muleone@okhdfcbank/Pay")
    assert (n["mode"], n["cp_vpa"], n["ref_in_narr"]) == ("UPI", "muleone@okhdfcbank", RRN1)
    n = generic.parse_narration("NEFT DR-HDFC0000123-MULE ONE-NETBANK, MUM-HDFCN52026110212345-RENT")
    assert (n["mode"], n["ref_in_narr"], n["cp_ifsc"]) == ("NEFT", "HDFCN52026110212345", "HDFC0000123")
    n = generic.parse_narration("RTGS/HDFCR52026110212345678/MULE ONE")
    assert (n["mode"], n["ref_in_narr"]) == ("RTGS", "HDFCR52026110212345678")
    n = generic.parse_narration(f"IMPS-{RRN2}-MULE TWO-ICIC0000456-XXXXXXXX4567")
    assert (n["mode"], n["ref_in_narr"], n["cp_acct_last4"]) == ("IMPS", RRN2, "4567")
    n = generic.parse_narration("IMPS/P2A/629311112222/9876543210/MULE")       # a mobile number is not an account
    assert n["cp_acct"] is None
    assert generic.parse_narration("ATM WDL ATM CASH 1234 CHENNAI")["mode"] == "ATM"
    assert generic.parse_narration("SMS ALERT CHARGES QTR")["mode"] == "CHG"
    assert generic.REVERSAL_RE.search("UPI/REV/123/FAILED") and not generic.REVERSAL_RE.search("RETAIL STORE")


def test_column_roles_and_amount_formats():
    assert generic.guess_role("Withdrawal Amount (INR )") == "debit"
    assert generic.guess_role("Debit/Credit") == "drcr"
    assert generic.guess_role("Value Dt") == "value_date"
    assert generic.guess_role("Chq./Ref.No.") == "ref"
    assert generic.money("1,23,456.78 Cr") == (123456.78, "CR")
    assert generic.money("(500.00)") == (-500.0, "")
    assert generic.money("Rs. 50") == (50.0, "")
    assert generic.parse_date("20-Oct-2026 14:05")[1] is True
    assert generic.parse_date("20/10/26")[1] is False


def test_wrapped_narration_and_single_amount_column(tmp_path):
    f = _csv(tmp_path / "statement_123456789012.csv", [
        ["Account No.", "123456789012"], ["Opening Balance", "10,000.00 Cr"], [],
        ["Tran Date", "Particulars", "Amount", "Dr / Cr", "Balance"],
        ["01-11-2026", "UPI/DR/629355556666/SOMEONE", "1,000.00", "DR", "9,000.00 Cr"],
        ["", "/someone@ybl/rent", "", "", ""],
        ["02-11-2026", "NEFT CR-SBIN0009999-EMPLOYER-SBINN52026110212345", "5,000.00", "CR", "14,000.00 Cr"],
        ["", "Closing balance", "", "", "14,000.00"],
    ])
    st = parse_statement(f)
    assert st.recon["passed"] and len(st.rows) == 2 and st.opening_balance == 10000.0
    assert st.rows.narration.iloc[0].endswith("/someone@ybl/rent")
    assert st.rows.cp_vpa.iloc[0] == "someone@ybl"
    assert st.rows.direction.tolist() == ["D", "C"]


def test_saved_format_for_unusual_layout(tmp_path):
    f = _csv(tmp_path / "coop_998877665544.csv", [
        ["A/c 998877665544"], [],
        ["Tran Dt", "Remarks", "Out", "In", "Bal"],
        ["03.11.2026", "UPI/629312121212/x@ybl", "100.00", "", "900.00"],
    ])
    with pytest.raises(ValueError, match="Could not find the transaction table"):
        parse_statement(f)
    fmt = {"name": "Coop bank v1", "bank": "COOP", "date_format": "%d.%m.%Y",
           "columns": {"date": "Tran Dt", "narration": "Remarks", "debit": "Out", "credit": "In", "balance": "Bal"}}
    st = parse_statement(f, [fmt])
    assert st.fmt == "Coop bank v1" and st.bank == "COOP" and st.account == "998877665544"
    assert st.rows.amount.tolist() == [100.0] and st.opening_balance == 1000.0


# ------------------------------------------------------------------ tracing across real layouts
def test_trace_across_three_real_banks(bank_files, tmp_path):
    files, complaint = bank_files
    case = load_case([], [complaint], tmp_path / "audit.jsonl", statement_paths=files)
    assert len(case.reversals) == 1                    # the failed UPI and its reversal are netted out
    assert len(case.seeds) == 1
    pairs = case.res.pairs
    assert set(zip(pairs.src, pairs.dst)) == {(VICTIM, MULE1), (MULE1, MULE2)}
    # matched by reference although the two banks posted the payment on different days
    assert set(pairs.method) <= {"ref", "ref_suffix"} and not pairs.needs_review.any()
    p = plan_case(case, None)
    assert abs(p.summary["conservation_gap"]) < 1
    assert set(p.liens.account) == {MULE1, MULE2}
    assert p.summary["cashed_out"] > 0                  # mule 2's ATM withdrawal
    assert p.summary["victim_loss_total"] == 25000.0


def test_officer_decisions_override_matching(bank_files, tmp_path):
    files, complaint = bank_files
    base = load_case([], [complaint], tmp_path / "a.jsonl", statement_paths=files)
    link = base.res.pairs[base.res.pairs.dst == MULE2].iloc[0]
    rejected = load_case([], [complaint], tmp_path / "b.jsonl", statement_paths=files,
                         decisions={"rejected": {(link.debit_uid, link.credit_uid)}})
    assert (MULE1, MULE2) not in set(zip(rejected.res.pairs.src, rejected.res.pairs.dst))
    p = plan_case(rejected, None)
    assert MULE2 not in set(p.liens.account)            # no link, no traced money, no hold
    confirmed = load_case([], [complaint], tmp_path / "c.jsonl", statement_paths=files,
                          decisions={"confirmed": {(link.debit_uid, link.credit_uid)}})
    m = confirmed.res.pairs[confirmed.res.pairs.dst == MULE2].iloc[0]
    assert m.method == "officer_confirmed" and not m.needs_review


def test_amount_time_only_matches_are_flagged_for_review(tmp_path):
    """Without any reference, two equal payments a minute apart cannot be told apart: flag, don't guess."""
    a = _csv(tmp_path / "A_111111111111.csv", [
        ["Account Number", "111111111111"], ["Opening Balance", "1000.00"], [],
        ["Date", "Narration", "Debit", "Credit", "Balance"],
        ["01/11/2026 10:00:00", "UPI TRANSFER TO B", "100.00", "", "900.00"],
        ["01/11/2026 10:01:00", "UPI TRANSFER TO C", "100.00", "", "800.00"]])
    b = _csv(tmp_path / "B_222222222222.csv", [
        ["Account Number", "222222222222"], ["Opening Balance", "0.00"], [],
        ["Date", "Narration", "Debit", "Credit", "Balance"],
        ["01/11/2026 10:00:30", "UPI TRANSFER FROM A", "", "100.00", "100.00"]])
    from tracehold.ingest import load_statements
    from tracehold.resolve import resolve
    _, txns = load_statements([a, b])
    pairs = resolve(txns).pairs
    assert len(pairs) == 1 and pairs.iloc[0].method == "amount_time"
    assert bool(pairs.iloc[0].needs_review) and bool(pairs.iloc[0].ambiguous)


def test_demo_statements_read_identically_without_demo_parsers(monkeypatch):
    """The generic reader, given the demo files, must read exactly what the dedicated demo parsers read."""
    import tracehold.ingest as ing
    root = Path(__file__).resolve().parents[1] / "data" / "statements" / "ring1_batch1"
    files = sorted(p for p in root.glob("*") if p.suffix in (".csv", ".pdf", ".xlsx"))
    expected = {f.name: ing.parse_statement(f) for f in files}
    monkeypatch.setattr(ing, "detect_format", lambda lines: (_ for _ in ()).throw(ValueError("no demo")))
    cols = ["ts", "direction", "amount", "balance"]
    for f in files:
        st = ing.parse_statement(f)
        exp = expected[f.name]
        assert st.fmt == "auto" and st.account == exp.account and st.recon["passed"], f.name
        assert st.rows[cols].reset_index(drop=True).equals(exp.rows[cols].reset_index(drop=True)), f.name


def test_csv_exports_are_safe_from_formula_injection():
    df = pd.DataFrame({"holder": ["=HYPERLINK(\"http://x\")", "+91 TRADERS", "NORMAL NAME"], "amount": [-5.0, 1.0, 2.0]})
    out = csv_safe(df)
    assert out.holder.tolist() == ["'=HYPERLINK(\"http://x\")", "'+91 TRADERS", "NORMAL NAME"]
    assert out.amount.tolist() == [-5.0, 1.0, 2.0]       # numbers untouched


def test_read_lines_rejects_unknown_types(tmp_path):
    f = tmp_path / "x.docx"
    f.write_bytes(b"PK")
    with pytest.raises(ValueError, match="Unsupported file type"):
        read_lines(f)


def test_full_demo_case_gives_same_plan_without_demo_parsers(monkeypatch, tmp_path):
    """End to end: reading every demo statement with the generic reader (no bank-specific code at all)
    finds the same 160 cross-bank links and the same hold plan as the dedicated demo parsers."""
    import tracehold.ingest as ing
    root = Path(__file__).resolve().parents[1] / "data"
    dirs = [root / "statements" / "ring1_batch1", root / "statements" / "ring1_batch2"]
    comps = [root / "complaints" / f"CASE-0{i}.json" for i in (1, 2, 3)]
    demo = load_case(dirs, comps, tmp_path / "a.jsonl")
    monkeypatch.setattr(ing, "detect_format", lambda lines: (_ for _ in ()).throw(ValueError("no demo")))
    gen = load_case(dirs, comps, tmp_path / "b.jsonl")
    key = lambda p: set(zip(p.src, p.dst, p.amount, p.ts))  # noqa: E731
    assert key(gen.res.pairs) == key(demo.res.pairs)
    a, b = plan_case(demo, None).summary, plan_case(gen, None).summary
    for k in ("victim_loss_total", "holdable_now", "accounts_to_lien", "cashed_out", "left_to_unknown_accounts"):
        assert a[k] == pytest.approx(b[k], abs=0.01), k
