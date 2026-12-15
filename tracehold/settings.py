"""Tunable settings: every threshold, cost and list that used to be buried in the code.

The defaults below reproduce the behaviour of earlier versions. To change anything, put only the
keys you want to override in a JSON file and point TRACEHOLD_CONFIG at it (or save it as
`tracehold_config.json` in the project folder). Example:

    {"detect": {"high_score": 6}, "plan": {"cost_low_risk": 8},
     "sink_vpas": {"newexchange.pay@somebank": "CRYPTO"}}

Nothing here is specific to a case, bank or scenario.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULTS: dict = {
    "detect": {
        # risk bands
        "high_score": 5, "medium_score": 3,
        # what counts as a large credit / structuring / fast pass-through
        "large_credit": 10000, "large_in_total": 100000, "fast_share": 0.7,
        "fast_window_min": 60, "out_of_character_window_h": 24, "out_of_character_multiple": 3,
        "structuring_low": 45000, "structuring_high": 50000, "structuring_min_count": 3,
        "pass_through_low": 0.9, "pass_through_high": 1.05, "pass_through_min_in": 50000,
        "dwell_max_min": 180, "dwell_min_in": 20000,
        "fan_window_h": 24, "fan_out_min": 4, "fan_in_min": 4, "fan_in_max_age_days": 90,
        "close_balance_ratio": 0.02, "close_balance_min_in": 50000,
        "cashout_share": 0.3, "cashout_min_out": 20000, "crypto_wallet_min": 20000,
        "age_new_days": 30, "age_young_days": 90,
        # business / nodal guard
        "business_min_payers": 30, "business_min_age_days": 180,
        "guard_name_keywords": ["NODAL", "POOL", "ESCROW"],
        "cashout_prefixes": ["SINK:ATM", "SINK:CRYPTO", "SINK:WALLET"],
        "crypto_wallet_prefixes": ["SINK:CRYPTO", "SINK:WALLET"],
        # cycle search
        "cycle_max_len": 4, "cycle_max_gap_h": 72, "cycle_candidate_score": 3,
        # rule points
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
    "resolve": {
        "match_window_s": 180, "suffix_min_len": 6,
        "confidence_ref": 1.0, "confidence_suffix": 0.9, "confidence_amount_time": 0.6,
        "auto_accept_min_confidence": 0.9,   # below this a match needs investigator confirmation (API)
    },
    # Cash-out counterparties (money leaves the banking system). In a real deployment this list
    # comes from investigators / I4C intelligence.
    "sink_vpas": {
        "coinvault.pay@palar": "CRYPTO", "bitnest.in@kaveri": "CRYPTO",
        "quikwallet.load@vaigai": "WALLET", "paywala.topup@tamira": "WALLET",
    },
}

_cache: dict | None = None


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


def get() -> dict:
    global _cache
    if _cache is None:
        cfg = copy.deepcopy(DEFAULTS)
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
