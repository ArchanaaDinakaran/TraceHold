"""Explainable mule detection.

Behavioural features per account, each rule producing a plain-English reason.
The same feature code runs on uploaded statements (investigation) and on the
generator's full ground-truth ledger (evaluation), so reported metrics come
from the exact code police would use.

Also flags business-like accounts (merchants, nodal/pool accounts). These are
guarded: they may receive tainted money innocently, so they get amount-only
holds and are expensive to include in a cut.
"""
from __future__ import annotations

import math
from collections import Counter, deque
from datetime import datetime

import numpy as np
import pandas as pd

from . import settings


def _T() -> dict:
    return settings.get()["detect"]


def account_rows(txns: pd.DataFrame, res) -> pd.DataFrame:
    """Normalized per-account rows with a resolved counterparty node per row."""
    df = txns[["uid", "account", "ts", "direction", "amount", "balance", "mode", "row_no"]].copy()
    cp = dict(res.cp_node)
    for p in res.pairs.itertuples() if len(res.pairs) else []:
        cp[p.debit_uid] = p.dst
        cp[p.credit_uid] = p.src
    df["cp"] = df.uid.map(cp)
    return df


def _median_dwell_minutes(g: pd.DataFrame) -> float | None:
    """FIFO wait between money arriving and leaving, amount-weighted median (minutes)."""
    lots, waits = deque(), []
    for r in g.itertuples():
        if r.direction == "C":
            lots.append([r.amount, r.ts])
        else:
            rest = r.amount
            while rest > 0.005 and lots:
                lot = lots[0]
                take = min(lot[0], rest)
                waits.append(((r.ts - lot[1]).total_seconds() / 60, take))
                lot[0] -= take
                rest -= take
                if lot[0] <= 0.005:
                    lots.popleft()
    if not waits:
        return None
    waits.sort()
    total = sum(w for _, w in waits)
    acc = 0.0
    for m, w in waits:
        acc += w
        if acc >= total / 2:
            return m
    return waits[-1][0]


def _out_of_character(g: pd.DataFrame, min_amt: float | None = None, window_h: float | None = None) -> float:
    """Share (by amount) of large credits that are at least 3x the account's usual credit AND leave
    within a day. A trading history of small receipts followed by large credits forwarded onward is the
    signature of a bought account, even when the mule holds the money for a few hours."""
    T = _T()
    min_amt = T["large_credit"] if min_amt is None else min_amt
    window_h = T["out_of_character_window_h"] if window_h is None else window_h
    cr = g[g.direction == "C"]
    small = cr[cr.amount < min_amt].amount
    if len(small) < 10:
        return 0.0
    usual = float(small.median())
    big = cr[cr.amount >= max(min_amt, T["out_of_character_multiple"] * usual)]
    if big.empty:
        return 0.0
    dr = g[g.direction == "D"]
    fast = 0.0
    for r in big.itertuples():
        out = dr[(dr.ts >= r.ts) & (dr.ts <= r.ts + pd.Timedelta(hours=window_h))].amount.sum()
        if out >= 0.8 * r.amount:
            fast += r.amount
    return round(fast / float(big.amount.sum()), 3)


def _large_fast_out(g: pd.DataFrame, min_amt: float | None = None, window_min: float | None = None) -> tuple[float, float]:
    """Large credits judged on their own: share (by amount) followed within the window by debits worth
    at least 80% of the credit. Old small credits cannot dilute this, so aged accounts bought for
    laundering (and real-looking trading history) do not hide a fast pass-through."""
    T = _T()
    min_amt = T["large_credit"] if min_amt is None else min_amt
    window_min = T["fast_window_min"] if window_min is None else window_min
    big = g[(g.direction == "C") & (g.amount >= min_amt)]
    if big.empty:
        return 0.0, 0.0
    dr = g[g.direction == "D"]
    fast = 0.0
    for r in big.itertuples():
        out = dr[(dr.ts >= r.ts) & (dr.ts <= r.ts + pd.Timedelta(minutes=window_min))].amount.sum()
        if out >= 0.8 * r.amount:
            fast += r.amount
    total = float(big.amount.sum())
    return round(fast / total, 3), round(total, 2)


def _max_distinct_24h(ts: list, cps: list, window_h: float | None = None) -> int:
    """Most distinct counterparties inside any sliding window (default 24 h)."""
    limit = 3600 * (_T()["fan_window_h"] if window_h is None else window_h)
    best, left, cnt = 0, 0, Counter()
    for right in range(len(ts)):
        cnt[cps[right]] += 1
        while (ts[right] - ts[left]).total_seconds() > limit:
            cnt[cps[left]] -= 1
            if cnt[cps[left]] == 0:
                del cnt[cps[left]]
            left += 1
        best = max(best, len(cnt))
    return best


def features(rows: pd.DataFrame, meta: dict) -> pd.DataFrame:
    """meta: account -> {'open_date': datetime|None, 'holder': str, 'opening_balance': float}"""
    T = _T()
    cash_prefixes, cw_prefixes = tuple(T["cashout_prefixes"]), tuple(T["crypto_wallet_prefixes"])
    out = []
    for acct, g in rows.sort_values(["account", "ts", "row_no"]).groupby("account", sort=False):
        m = meta.get(acct, {})
        cr, dr = g[g.direction == "C"], g[g.direction == "D"]
        tin, tout = cr.amount.sum(), dr.amount.sum()
        big = cr[cr.amount >= T["large_credit"]]
        ref_ts = big.ts.iloc[0] if len(big) else g.ts.iloc[-1]
        od = m.get("open_date")
        age = (ref_ts - od).days if od is not None else 9999
        cash_mask = dr.cp.astype(str).str.startswith(cash_prefixes)
        cps_in = cr.cp.astype(str)
        out.append({
            "account": acct, "holder": m.get("holder", ""),
            "n_credits": len(cr), "n_debits": len(dr), "total_in": round(tin, 2), "total_out": round(tout, 2),
            "pass_through": round(tout / tin, 3) if tin > 0 else 0.0,
            "median_dwell_min": _median_dwell_minutes(g),
            "fan_out_24h": _max_distinct_24h(list(dr.ts), list(dr.cp.astype(str))) if len(dr) else 0,
            "fan_in_24h": _max_distinct_24h(list(cr.ts), list(cps_in)) if len(cr) else 0,
            "distinct_payers": cps_in.nunique(),
            "account_age_days": age,
            "closing_balance": float(g.balance.iloc[-1]),
            "peak_balance": float(g.balance.max()),
            "n_structuring": int(((dr.amount >= T["structuring_low"]) & (dr.amount < T["structuring_high"])).sum()),
            "cashout_share": round(dr.amount[cash_mask].sum() / tout, 3) if tout > 0 else 0.0,
            "crypto_wallet_out": round(dr.amount[dr.cp.astype(str).str.startswith(cw_prefixes)].sum(), 2),
            "round_share": round(((dr.amount % 1000) == 0).mean(), 3) if len(dr) else 0.0,
            **dict(zip(("large_fast_share", "large_in"), _large_fast_out(g))),
            "out_of_character_share": _out_of_character(g),
        })
    return pd.DataFrame(out)


def time_respecting_cycles(edges: pd.DataFrame, candidates: set, max_len: int | None = None,
                           max_gap_h: float | None = None) -> set:
    """Accounts on a cycle A->B->...->A where each hop happens after the previous one."""
    T = _T()
    max_len = T["cycle_max_len"] if max_len is None else max_len
    max_gap_h = T["cycle_max_gap_h"] if max_gap_h is None else max_gap_h
    by_src: dict[str, list] = {}
    for e in edges.itertuples():
        if e.src in candidates and e.dst in candidates:
            by_src.setdefault(e.src, []).append((e.ts, e.dst))
    for v in by_src.values():
        v.sort()
    on_cycle = set()

    def dfs(start, node, t, path):
        if len(path) > max_len:
            return
        for ts, nxt in by_src.get(node, []):
            if ts <= t or (ts - t).total_seconds() > max_gap_h * 3600:
                continue
            if nxt == start and len(path) >= 2:
                on_cycle.update(path)
                continue
            if nxt not in path:
                dfs(start, nxt, ts, path + [nxt])

    for s in by_src:
        for ts, nxt in by_src[s]:
            if nxt != s:
                dfs(s, nxt, ts, [s, nxt])
    return on_cycle


def score(f: pd.DataFrame, cycles: set = frozenset()) -> pd.DataFrame:
    """Rule points + reasons. Bands and points come from settings (default: >=5 HIGH, 3-4 MEDIUM)."""
    T = _T()
    P = T["points"]
    win = T["fast_window_min"]
    within = "an hour" if win == 60 else f"{win:g} min"
    rows = []
    for r in f.itertuples():
        pts, why = 0, []
        named_pool = any(w.upper() in str(r.holder).upper() for w in T["guard_name_keywords"])
        looks_biz = r.distinct_payers >= T["business_min_payers"] and r.account_age_days >= T["business_min_age_days"]
        # A business history does not protect an account whose large credits leave within the hour
        # (the pattern of purchased aged current accounts used by 'banker panel' syndicates).
        large_in = getattr(r, "large_in", 0)
        fast_big = large_in >= T["large_in_total"] and getattr(r, "large_fast_share", 0) >= T["fast_share"]
        odd_big = (looks_biz and large_in >= T["large_in_total"]
                   and getattr(r, "out_of_character_share", 0) >= T["fast_share"])
        biz = named_pool or (looks_biz and not fast_big and not odd_big)
        if r.account_age_days < T["age_new_days"]:
            pts += P["age_new"]
            why.append(f"account was {r.account_age_days} days old when large credits began")
        elif r.account_age_days < T["age_young_days"]:
            pts += P["age_young"]
            why.append(f"account is only {r.account_age_days} days old")
        if r.total_in >= T["pass_through_min_in"] and T["pass_through_low"] <= r.pass_through <= T["pass_through_high"]:
            pts += P["pass_through"]
            why.append(f"passed on {r.pass_through:.0%} of the ₹{r.total_in:,.0f} it received")
        if r.median_dwell_min is not None and r.total_in >= T["dwell_min_in"] and r.median_dwell_min < T["dwell_max_min"]:
            pts += P["dwell"]
            why.append(f"money stayed a median of {r.median_dwell_min:.0f} min before leaving")
        if fast_big and not named_pool:
            pts += P["fast_big"]
            why.append(f"{r.large_fast_share:.0%} of ₹{r.large_in:,.0f} in large credits left within {within}"
                       + (" despite an established business history" if looks_biz else ""))
        elif odd_big and not named_pool:
            pts += P["fast_big"]
            why.append(f"trading history of small receipts, then {r.out_of_character_share:.0%} of ₹{r.large_in:,.0f} "
                       "in unusually large credits forwarded within a day")
        if r.fan_out_24h >= T["fan_out_min"] and not biz:
            pts += P["fan_out"]
            why.append(f"paid {r.fan_out_24h} different counterparties within 24 h")
        if r.fan_in_24h >= T["fan_in_min"] and r.account_age_days < T["fan_in_max_age_days"]:
            pts += P["fan_in"]
            why.append(f"received from {r.fan_in_24h} different senders within 24 h")
        if r.total_in >= T["close_balance_min_in"] and r.closing_balance < T["close_balance_ratio"] * r.total_in:
            pts += P["closing_balance"]
            why.append(f"balance left at ₹{r.closing_balance:,.0f}")
        if r.n_structuring >= T["structuring_min_count"]:
            pts += P["structuring"]
            why.append(f"{r.n_structuring} payments just under ₹{T['structuring_high']:,.0f}")
        if r.cashout_share >= T["cashout_share"] and r.total_out >= T["cashout_min_out"]:
            pts += P["cashout"]
            why.append(f"{r.cashout_share:.0%} of outflow went to ATM/crypto/wallet")
        if r.crypto_wallet_out >= T["crypto_wallet_min"]:
            pts += P["crypto_wallet"]
            why.append(f"₹{r.crypto_wallet_out:,.0f} sent to crypto exchanges / wallets")
        if r.account in cycles:
            pts += P["cycle"]
            why.append("part of a time-ordered money loop")
        rows.append({"account": r.account, "score": pts,
                     "risk": "HIGH" if pts >= T["high_score"] else "MEDIUM" if pts >= T["medium_score"] else "LOW",
                     "business_guard": bool(biz),
                     "reasons": "; ".join(why) if why else "no mule indicators"})
    return f.merge(pd.DataFrame(rows), on="account")


def detect(txns: pd.DataFrame, res, stmts: dict) -> pd.DataFrame:
    rows = account_rows(txns, res)
    meta = {a: {"open_date": s.open_date, "holder": s.holder, "opening_balance": s.opening_balance}
            for a, s in stmts.items()}
    f = features(rows, meta)
    edges = res.pairs[["src", "dst", "ts"]] if len(res.pairs) else pd.DataFrame(columns=["src", "dst", "ts"])
    pre = score(f)
    cand = set(pre.loc[pre.score >= _T()["cycle_candidate_score"], "account"])
    return score(f, time_respecting_cycles(edges, cand))


# ------------------------------------------------------------------ evaluation
def rows_from_ledger(ledger: pd.DataFrame, accounts: pd.DataFrame) -> pd.DataFrame:
    """Turn the ground-truth ledger into per-account rows (as if we had every statement)."""
    internal = set(accounts.acct.astype(str))
    ledger = ledger.copy()
    ledger["src"], ledger["dst"] = ledger.src.astype(str), ledger.dst.astype(str)
    out = []
    for r in ledger.itertuples():
        if r.src in internal:
            out.append((r.src, r.ts, "D", r.amount, r.dst, r.mode, r.Index))
        if r.dst in internal:
            out.append((r.dst, r.ts, "C", r.amount, r.src, r.mode, r.Index))
    df = pd.DataFrame(out, columns=["account", "ts", "direction", "amount", "cp", "mode", "row_no"])
    df["ts"] = pd.to_datetime(df.ts, format="ISO8601")
    df["cp"] = df.cp.str.replace(r"^EXT:MERCH:", "VPA:", regex=True)
    opening = dict(zip(accounts.acct.astype(str), accounts.opening_balance))
    df = df.sort_values(["account", "ts", "row_no"])
    df["signed"] = np.where(df.direction == "C", df.amount, -df.amount)
    df["balance"] = df.groupby("account").signed.cumsum() + df.account.map(opening)
    return df.drop(columns="signed")


def evaluate(ground_truth_dir: str) -> dict:
    from sklearn.ensemble import IsolationForest, RandomForestClassifier
    from sklearn.metrics import precision_recall_fscore_support, roc_auc_score
    from sklearn.model_selection import StratifiedKFold, cross_val_predict

    led = pd.read_csv(f"{ground_truth_dir}/ledger.csv", dtype={"src": str, "dst": str, "ref": str, "case_id": str, "note": str})
    acc = pd.read_csv(f"{ground_truth_dir}/accounts.csv", dtype={"acct": str})
    rows = rows_from_ledger(led, acc)
    meta = {r.acct: {"open_date": datetime.fromisoformat(r.open_date), "holder": r.name,
                     "opening_balance": r.opening_balance} for r in acc.itertuples()}
    f = features(rows, meta)
    internal_edges = rows[(rows.direction == "D") & rows.cp.isin(set(acc.acct))].rename(
        columns={"account": "src", "cp": "dst"})[["src", "dst", "ts"]]
    pre = score(f)
    s = score(f, time_respecting_cycles(internal_edges, set(pre.loc[pre.score >= _T()["cycle_candidate_score"], "account"])))
    s = s.merge(acc[["acct", "is_mule", "kind"]], left_on="account", right_on="acct")
    y = s.is_mule.values
    out = {"accounts": int(len(s)), "mules": int(y.sum())}

    pred = (s.score >= _T()["high_score"]).astype(int).values
    p, r, f1, _ = precision_recall_fscore_support(y, pred, average="binary", zero_division=0)
    out["rules"] = {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3),
                    "roc_auc": round(roc_auc_score(y, s.score), 3),
                    "flagged": int(pred.sum()),
                    "false_positives": s.loc[(pred == 1) & (y == 0), ["account", "kind", "score", "reasons"]]
                    .to_dict("records")}

    X = s[["pass_through", "fan_out_24h", "fan_in_24h", "account_age_days", "n_structuring",
           "cashout_share", "round_share", "n_credits", "n_debits"]].copy()
    X["median_dwell_min"] = s.median_dwell_min.fillna(1e5)
    X["log_in"] = np.log1p(s.total_in)
    X["close_ratio"] = s.closing_balance / (s.total_in + 1)
    iso = IsolationForest(n_estimators=300, contamination=max(y.mean(), 0.005), random_state=0).fit(X)
    iso_s = -iso.score_samples(X)
    ip = (iso.predict(X) == -1).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(y, ip, average="binary", zero_division=0)
    out["isolation_forest"] = {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3),
                               "roc_auc": round(roc_auc_score(y, iso_s), 3)}

    cv = StratifiedKFold(n_splits=4, shuffle=True, random_state=0)
    rf = RandomForestClassifier(n_estimators=300, class_weight="balanced", random_state=0)
    prob = cross_val_predict(rf, X, y, cv=cv, method="predict_proba")[:, 1]
    rp = (prob >= 0.5).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(y, rp, average="binary", zero_division=0)
    out["random_forest_cv"] = {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3),
                               "roc_auc": round(roc_auc_score(y, prob), 3),
                               "note": "trained and tested on the same generator; optimistic by construction"}
    out["guarded_accounts_flagged_high"] = int(((s.business_guard) & (s.score >= _T()["high_score"])).sum())
    return out
