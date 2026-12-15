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

CASHOUT_PREFIXES = ("SINK:ATM", "SINK:CRYPTO", "SINK:WALLET")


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


def _max_distinct_24h(ts: list, cps: list) -> int:
    best, left, cnt = 0, 0, Counter()
    for right in range(len(ts)):
        cnt[cps[right]] += 1
        while (ts[right] - ts[left]).total_seconds() > 86400:
            cnt[cps[left]] -= 1
            if cnt[cps[left]] == 0:
                del cnt[cps[left]]
            left += 1
        best = max(best, len(cnt))
    return best


def features(rows: pd.DataFrame, meta: dict) -> pd.DataFrame:
    """meta: account -> {'open_date': datetime|None, 'holder': str, 'opening_balance': float}"""
    out = []
    for acct, g in rows.sort_values(["account", "ts", "row_no"]).groupby("account", sort=False):
        m = meta.get(acct, {})
        cr, dr = g[g.direction == "C"], g[g.direction == "D"]
        tin, tout = cr.amount.sum(), dr.amount.sum()
        big = cr[cr.amount >= 10000]
        ref_ts = big.ts.iloc[0] if len(big) else g.ts.iloc[-1]
        od = m.get("open_date")
        age = (ref_ts - od).days if od is not None else 9999
        cash_mask = dr.cp.astype(str).str.startswith(CASHOUT_PREFIXES)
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
            "n_structuring": int(((dr.amount >= 45000) & (dr.amount < 50000)).sum()),
            "cashout_share": round(dr.amount[cash_mask].sum() / tout, 3) if tout > 0 else 0.0,
            "crypto_wallet_out": round(dr.amount[dr.cp.astype(str).str.startswith(("SINK:CRYPTO", "SINK:WALLET"))].sum(), 2),
            "round_share": round(((dr.amount % 1000) == 0).mean(), 3) if len(dr) else 0.0,
        })
    return pd.DataFrame(out)


def time_respecting_cycles(edges: pd.DataFrame, candidates: set, max_len: int = 4,
                           max_gap_h: float = 72) -> set:
    """Accounts on a cycle A->B->...->A where each hop happens after the previous one."""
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
    """Rule points + reasons. score >= 5 -> HIGH, 3-4 -> MEDIUM."""
    rows = []
    for r in f.itertuples():
        pts, why = 0, []
        biz = (r.distinct_payers >= 30 and r.account_age_days >= 180) or \
              any(w in str(r.holder).upper() for w in ("NODAL", "POOL", "ESCROW"))
        if r.account_age_days < 30:
            pts += 2
            why.append(f"account was {r.account_age_days} days old when large credits began")
        elif r.account_age_days < 90:
            pts += 1
            why.append(f"account is only {r.account_age_days} days old")
        if r.total_in >= 50000 and 0.9 <= r.pass_through <= 1.05:
            pts += 2
            why.append(f"passed on {r.pass_through:.0%} of the ₹{r.total_in:,.0f} it received")
        if r.median_dwell_min is not None and r.total_in >= 20000 and r.median_dwell_min < 180:
            pts += 2
            why.append(f"money stayed a median of {r.median_dwell_min:.0f} min before leaving")
        if r.fan_out_24h >= 4 and not biz:
            pts += 1
            why.append(f"paid {r.fan_out_24h} different counterparties within 24 h")
        if r.fan_in_24h >= 4 and r.account_age_days < 90:
            pts += 1
            why.append(f"received from {r.fan_in_24h} different senders within 24 h")
        if r.total_in >= 50000 and r.closing_balance < 0.02 * r.total_in:
            pts += 1
            why.append(f"balance left at ₹{r.closing_balance:,.0f}")
        if r.n_structuring >= 3:
            pts += 2
            why.append(f"{r.n_structuring} payments just under ₹50,000")
        if r.cashout_share >= 0.3 and r.total_out >= 20000:
            pts += 1
            why.append(f"{r.cashout_share:.0%} of outflow went to ATM/crypto/wallet")
        if r.crypto_wallet_out >= 20000:
            pts += 1
            why.append(f"₹{r.crypto_wallet_out:,.0f} sent to crypto exchanges / wallets")
        if r.account in cycles:
            pts += 1
            why.append("part of a time-ordered money loop")
        rows.append({"account": r.account, "score": pts,
                     "risk": "HIGH" if pts >= 5 else "MEDIUM" if pts >= 3 else "LOW",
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
    cand = set(pre.loc[pre.score >= 3, "account"])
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
    s = score(f, time_respecting_cycles(internal_edges, set(pre.loc[pre.score >= 3, "account"])))
    s = s.merge(acc[["acct", "is_mule", "kind"]], left_on="account", right_on="acct")
    y = s.is_mule.values
    out = {"accounts": int(len(s)), "mules": int(y.sum())}

    pred = (s.score >= 5).astype(int).values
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
    out["guarded_accounts_flagged_high"] = int(((s.business_guard) & (s.score >= 5)).sum())
    return out
