"""The Goa / Candolim 'banker panel' replica, run end to end from the committed example data.

examples/goa_candolim holds synthetic statements (CSV, Excel, PDF), 40 complaints and an answer key. It copies
the *publicly reported pattern* of the Aug 2026 Candolim raid; no real victim, account or statement is used.
These tests load exactly the files a user would upload and score the result against the answer key.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from tracehold.pipeline import detect_as_of, load_case, plan_case
from tracehold.trace import RULES, trace

GOA = Path(__file__).resolve().parents[1] / "examples" / "goa_candolim"
ROUND1, ROUND2, DECOYS = (GOA / "statements" / d for d in ("round1_first_requests", "round2_follow_up",
                                                           "decoys_legitimate"))
COMPLAINTS = sorted((GOA / "complaints").glob("*.json"))

pytestmark = pytest.mark.skipif(not GOA.exists(), reason="Goa example data not present")


@pytest.fixture(scope="module")
def key():
    acc = pd.read_csv(GOA / "answer_key" / "accounts.csv", dtype={"acct": str, "phone": str})
    return {"mules": set(acc[acc.is_mule == 1].acct), "vpa": dict(zip(acc.acct, acc.vpa))}


@pytest.fixture(scope="module")
def round1(tmp_path_factory):
    return load_case([ROUND1], COMPLAINTS, tmp_path_factory.mktemp("g1") / "audit.jsonl")


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    """Both request rounds plus the legitimate decoys: everything police would eventually hold."""
    return load_case([ROUND1, ROUND2, DECOYS], COMPLAINTS, tmp_path_factory.mktemp("g2") / "audit.jsonl")


def _accounts(folder):
    return {p.stem.split("_")[1] for p in folder.glob("*")}


def test_example_data_is_complete():
    assert len(list(ROUND1.glob("*"))) == 100 and len(list(ROUND2.glob("*"))) == 36
    assert len(COMPLAINTS) == 40
    assert {p.suffix for p in ROUND1.glob("*")} == {".csv", ".xlsx", ".pdf"}   # three statement formats


def test_every_statement_reconciles_and_every_fraud_payment_is_found(full):
    assert all(s.recon["passed"] for s in full.stmts.values())
    reported = sum(len(c["fraud_transactions"]) for c in full.complaints)
    assert reported == 71 and len(full.seeds) == reported


def test_mule_detection_against_answer_key(full, key):
    det = full.det[~full.det.account.isin(full.victims)]
    high = set(det[(det.risk == "HIGH") & ~det.business_guard].account)
    mules_here = set(det.account) & key["mules"]
    assert len(mules_here) == 96
    assert high <= key["mules"], "a legitimate account was flagged HIGH"        # precision 100%
    assert len(high) / len(mules_here) >= 0.85                                  # recall (HIGH) ~88%
    assert not (set(det[det.business_guard].account) & key["mules"]), "a mule was protected as a business"


def test_legitimate_decoys_are_not_flagged_high(full):
    det = full.det.set_index("account")
    decoys = det.loc[sorted(_accounts(DECOYS) & set(det.index))]
    assert len(decoys) >= 70
    assert (decoys.risk != "HIGH").all()
    assert decoys.business_guard.sum() >= 60                                    # real businesses stay protected


@pytest.mark.parametrize("rule", RULES)
def test_victim_money_is_conserved_under_every_rule(full, rule):
    r = trace(full.events, full.stmts, full.seeds, rule, victims=full.victims)
    assert abs(r.conservation_gap(full.victims)) < 1.0
    assert not r.mismatches


def test_round1_asks_for_exactly_the_round2_accounts(round1, key):
    """Round-1 statements only: the next-request list must point at the layer-3 / collector accounts."""
    nr = plan_case(round1, None).next_requests
    wanted = _accounts(ROUND2)
    asked = {a for a in wanted if a in set(nr.identifier) or key["vpa"][a] in set(nr.identifier)}
    assert asked == wanted


def test_golden_hour_plan_has_no_hindsight(full):
    """At complaint + 30 min the plan may only use rows up to then, and still produces a sound hold plan."""
    first = min(datetime.fromisoformat(c["complaint_ts"]) for c in full.complaints)
    t = first + timedelta(minutes=30)
    early, late = detect_as_of(full, t), full.det
    m = early.merge(late, on="account", suffixes=("_early", "_late"))
    assert (m.total_in_early <= m.total_in_late + 0.01).all() and (m.total_in_early < m.total_in_late).any()
    p = plan_case(full, as_of=t)
    assert len(p.liens) > 0 and abs(p.summary["conservation_gap"]) < 1.0
    guarded = set(p.liens[p.liens.business_guard].account)
    assert not (set(p.cut["accounts"]) & guarded), "the cut must avoid protected businesses"
    assert (p.liens.hold_amount <= p.liens.band_max + 0.01).all()


def test_full_trail_plan(full):
    p = plan_case(full, as_of=None)
    assert abs(p.summary["conservation_gap"]) < 1.0
    assert p.summary["accounts_to_lien"] > 50
    assert p.cut["accounts"], "a minimum-cost cut should exist for this network"
    assert (p.curve.recoverable_share.dropna().between(0, 1.0001)).all()
