"""Every tunable number and list TraceHold uses, each with the reason it has that value.

Nothing case-specific lives in code. Thresholds are here; reference data (banks, UPI handles,
cash-out counterparties) is in tracehold/reference/*.json. To change anything, put only the keys
you want to override in a JSON file and point TRACEHOLD_CONFIG at it (or save it as
`tracehold_config.json` in the project folder):

    {"detect": {"high_score": 6}, "timeline": {"golden_hour_min": 45}}

Each value carries one of four kinds of reason (see WHY below and docs/SETTINGS.md):
  LAW        set by statute, RBI / I4C rules or SOP; change only if the rule changes
  PAYMENTS   follows from how Indian payment systems behave
  HEURISTIC  a judgement call, checked on the synthetic demo and Goa data only; recalibrate on real
             closed cases before relying on it (tests/test_goa_case.py shows the effect of a change)
  ENGINEERING  a practical limit (speed, noise), with no effect on who is flagged or held
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCE_DIR = Path(os.environ.get("TRACEHOLD_REFERENCE_DIR") or Path(__file__).resolve().parent / "reference")

DEFAULTS: dict = {
    "timeline": {"golden_hour_min": 30},
    "resolve": {
        "match_window_s": {"UPI": 180, "IMPS": 180, "NEFT": 21600, "RTGS": 14400},
        "ref_window_s": 259200, "reversal_window_s": 604800, "suffix_min_len": 6,
        "confidence_ref": 1.0, "confidence_suffix": 0.9, "confidence_amount_time": 0.6,
        "review_below_confidence": 0.9,
    },
    "detect": {
        "high_score": 5, "medium_score": 3,
        "large_credit": 10000, "large_in_total": 100000, "fast_share": 0.7,
        "fast_window_min": 60, "out_of_character_window_h": 24, "out_of_character_multiple": 3,
        "structuring_low": 45000, "structuring_high": 50000, "structuring_min_count": 3,
        "pass_through_low": 0.9, "pass_through_high": 1.05, "pass_through_min_in": 50000,
        "dwell_max_min": 180, "dwell_min_in": 20000,
        "fan_window_h": 24, "fan_out_min": 4, "fan_in_min": 4, "fan_in_max_age_days": 90,
        "close_balance_ratio": 0.02, "close_balance_min_in": 50000,
        "cashout_share": 0.3, "cashout_min_out": 20000, "crypto_wallet_min": 20000,
        "age_new_days": 30, "age_young_days": 90,
        "business_min_payers": 30, "business_min_age_days": 180,
        "guard_name_keywords": ["NODAL", "POOL", "ESCROW"],
        "cashout_prefixes": ["SINK:ATM", "SINK:CRYPTO", "SINK:WALLET"],
        "crypto_wallet_prefixes": ["SINK:CRYPTO", "SINK:WALLET"],
        "cycle_max_len": 4, "cycle_max_gap_h": 72, "cycle_candidate_score": 3,
        "points": {"age_new": 2, "age_young": 1, "pass_through": 2, "dwell": 2, "fast_big": 3,
                   "fan_out": 1, "fan_in": 1, "closing_balance": 1, "structuring": 2,
                   "cashout": 1, "crypto_wallet": 1, "cycle": 1},
    },
    "plan": {
        "cost_high_risk": 1, "cost_medium_risk": 2, "cost_unknown_external": 2, "cost_low_risk": 5,
        "cost_guarded": 1000,
        "response_delay_min": 60, "curve_hours": 72, "curve_step_min": 10,
        "min_lien": 1.0, "min_prospective_shortfall": 1000.0, "min_frontier_amount": 500.0,
        "default_p_still_there": 0.5,
    },
    "ingest": {"max_pdf_pages": 2000, "header_scan_rows": 400},
}

_H = "HEURISTIC"
WHY: dict[str, tuple[str, str]] = {
    "timeline.golden_hour_min": ("LAW", "The 1930 / CFCFRMS 'golden hour': a hold requested within about 30 min of the "
                                 "complaint usually still finds the money. Sets the default replay time."),
    "resolve.match_window_s": ("PAYMENTS", "Amount+time matching with no shared reference. UPI and IMPS post on both "
                               "sides within seconds (3 min allows clock skew); NEFT settles in half-hourly batches "
                               "and can post hours apart (6 h); RTGS is real-time but some banks post late (4 h)."),
    "resolve.ref_window_s": ("PAYMENTS", "When both sides carry the same RRN/UTR the match is certain, so the window "
                             "only has to cover holidays and next-day posting (3 days)."),
    "resolve.reversal_window_s": ("PAYMENTS", "RBI TAT rules require failed UPI/IMPS debits to be reversed within T+1 "
                                  "to T+5 days; 7 days covers that with a margin."),
    "resolve.suffix_min_len": ("PAYMENTS", "Some banks print only the last 6+ digits of the RRN. Shorter tails "
                               "collide too often to identify a payment."),
    "resolve.confidence_ref": ("ENGINEERING", "Same full reference on both sides: certain."),
    "resolve.confidence_suffix": ("ENGINEERING", "Reference tail matches: near certain, ranked just below a full match."),
    "resolve.confidence_amount_time": ("ENGINEERING", "Amount and time only: plausible, ranked below any reference match."),
    "resolve.review_below_confidence": ("ENGINEERING", "Links weaker than a reference match are flagged for an officer "
                                        "to confirm or reject before they are relied on."),
    "detect.high_score": (_H, "Points needed for HIGH risk: at least two strong indicators, or one plus several weak."),
    "detect.medium_score": (_H, "Points for MEDIUM: one strong indicator plus one weak."),
    "detect.large_credit": (_H, "A credit of Rs 10,000+ is 'large' for a savings account; most fraud tranches are larger."),
    "detect.large_in_total": (_H, "Fast-forwarding rules apply only once Rs 1 lakh+ in large credits arrived, so "
                              "small accounts are not flagged for paying a bill."),
    "detect.fast_share": (_H, "70% of large credits forwarded fast: most money passes through, not occasional."),
    "detect.fast_window_min": (_H, "Banker-panel mules forward within minutes; an hour separates them from people "
                               "who move money the same day for ordinary reasons."),
    "detect.out_of_character_window_h": (_H, "An aged account that suddenly forwards large credits within a day."),
    "detect.out_of_character_multiple": (_H, "A credit 3x the account's usual credit is out of character."),
    "detect.structuring_low": ("LAW", "Payments just under Rs 50,000 avoid PAN quoting (Income-tax Rule 114B) and "
                               "bank cash-transaction alerts; this is the lower edge of 'just under'."),
    "detect.structuring_high": ("LAW", "The Rs 50,000 threshold itself (Rule 114B)."),
    "detect.structuring_min_count": (_H, "Three such payments is a pattern; one or two can be chance."),
    "detect.pass_through_low": (_H, "Passing on 90%+ of what came in."),
    "detect.pass_through_high": (_H, "Up to 105%: a mule may add a little of its own balance."),
    "detect.pass_through_min_in": (_H, "Pass-through only counts on Rs 50,000+ received, so small accounts aren't flagged."),
    "detect.dwell_max_min": (_H, "Money that leaves within 3 h of arriving (median)."),
    "detect.dwell_min_in": (_H, "Dwell time is only judged on Rs 20,000+ received."),
    "detect.fan_window_h": (_H, "Fan-in / fan-out counted inside any 24 h window."),
    "detect.fan_out_min": (_H, "Paying 4+ different accounts within 24 h (splitting) when not a business."),
    "detect.fan_in_min": (_H, "Receiving from 4+ different senders within 24 h (collecting) on a young account."),
    "detect.fan_in_max_age_days": (_H, "Fan-in counts only for accounts under 90 days old; shops legitimately have many payers."),
    "detect.close_balance_ratio": (_H, "Left with under 2% of what came in: the account was emptied."),
    "detect.close_balance_min_in": (_H, "Emptying only counts on Rs 50,000+ received."),
    "detect.cashout_share": (_H, "30%+ of outflow to ATM, crypto or wallets."),
    "detect.cashout_min_out": (_H, "Cash-out share only counts on Rs 20,000+ out."),
    "detect.crypto_wallet_min": (_H, "Rs 20,000+ to crypto exchanges or wallets."),
    "detect.age_new_days": (_H, "Accounts under 30 days old when large credits begin are typical rented mule accounts."),
    "detect.age_young_days": (_H, "Under 90 days: still young, a weaker signal."),
    "detect.business_min_payers": (_H, "30+ distinct payers and 180+ days of history look like a real business, which "
                                   "is protected from holds unless it also forwards large credits fast."),
    "detect.business_min_age_days": (_H, "See business_min_payers."),
    "detect.guard_name_keywords": ("LAW", "Nodal, pool and escrow accounts hold other people's money (RBI PA/PG rules); "
                                   "freezing them hurts third parties, so they are never cut."),
    "detect.cashout_prefixes": ("ENGINEERING", "Node types that mean money left the banking system."),
    "detect.crypto_wallet_prefixes": ("ENGINEERING", "Node types that are crypto exchanges or wallets."),
    "detect.cycle_max_len": (_H, "Money loops up to 4 hops (round-tripping to fake turnover)."),
    "detect.cycle_max_gap_h": (_H, "Each hop of a loop within 72 h of the previous."),
    "detect.cycle_candidate_score": ("ENGINEERING", "Loops are searched only among already-suspicious accounts (speed)."),
    "detect.points": (_H, "Weight of each indicator. Strong (2-3): new account, pass-through, short dwell, fast large "
                      "credits, structuring. Weak (1): the rest."),
    "plan.cost_high_risk": (_H, "Min-cut cost of holding a HIGH-risk account: cheapest to hold."),
    "plan.cost_medium_risk": (_H, "MEDIUM risk costs twice as much: prefer holding clearer mules."),
    "plan.cost_unknown_external": (_H, "An account we have no statement for, same as MEDIUM."),
    "plan.cost_low_risk": (_H, "LOW risk: avoid holding unless there is no other way to block the route."),
    "plan.cost_guarded": ("ENGINEERING", "Protected businesses / nodal accounts: so large it is never chosen."),
    "plan.response_delay_min": (_H, "Default time between a hold request and the bank acting; the officer can change it."),
    "plan.curve_hours": ("ENGINEERING", "How far the delay-cost curve looks ahead."),
    "plan.curve_step_min": ("ENGINEERING", "Resolution of the delay-cost curve."),
    "plan.min_lien": ("ENGINEERING", "Holds under Rs 1 are rounding noise."),
    "plan.min_prospective_shortfall": (_H, "Prospective holds only when Rs 1,000+ already moved on, to avoid noise notices."),
    "plan.min_frontier_amount": (_H, "Ask for the next statement only when Rs 500+ went there."),
    "plan.default_p_still_there": (_H, "With no dwell history, assume an even chance the money is still there."),
    "ingest.max_pdf_pages": ("ENGINEERING", "Refuse absurd PDFs (resource exhaustion); a year of a busy account is a few hundred pages."),
    "ingest.header_scan_rows": ("ENGINEERING", "How far into a file to look for the transaction table's header row."),
}

_cache: dict | None = None


def _leaves(d: dict, prefix: str = ""):
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and key not in WHY:
            yield from _leaves(v, key + ".")
        else:
            yield key


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def _config_path() -> Path | None:
    env = os.environ.get("TRACEHOLD_CONFIG")
    if env:
        return Path(env)
    p = ROOT / "tracehold_config.json"
    return p if p.exists() else None


def reference(name: str) -> dict:
    return json.loads((REFERENCE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _sinks() -> dict:
    return {vpa: v["kind"] for vpa, v in reference("cashout_counterparties")["counterparties"].items()}


def get() -> dict:
    global _cache
    if _cache is None:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["sink_vpas"] = _sinks()
        p = _config_path()
        if p is not None:
            _merge(cfg, json.loads(p.read_text(encoding="utf-8")))
        _cache = cfg
    return _cache


def reload() -> dict:
    """Forget the cached settings (tests, or after editing the config file)."""
    global _cache
    _cache = None
    return get()


def table() -> list[dict]:
    """Every setting with its current value and reason (for docs/SETTINGS.md and the API)."""
    cfg = get()
    rows = []
    for key in _leaves(DEFAULTS):
        v = cfg
        for part in key.split("."):
            v = v[part]
        kind, why = WHY.get(key, ("", ""))
        rows.append({"key": key, "value": v, "kind": kind, "why": why})
    return rows
