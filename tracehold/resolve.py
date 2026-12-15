"""Cross-bank entity resolution.

Different banks show the same counterparty differently: a VPA in one statement,
a full account number in another, a masked 'XXXXXXXX1234' in a third. We link
them by matching the two sides of each transfer across uploaded statements:
same amount, near-identical time, and compatible reference numbers (full or
suffix match). Each match teaches us an alias (VPA / masked number -> account),
which then resolves rows we could not pair directly.

Unresolved counterparties become explicit external nodes; cash-out
counterparties (ATM, crypto exchange, wallet) become SINK nodes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import settings
from .banks import BANKS, bank_of_account, bank_of_vpa

TRANSFER_MODES = ["UPI", "IMPS", "NEFT", "RTGS"]
# Matching on amount + time alone (no reference on either side) must be tight: instant
# payments post within seconds; NEFT/RTGS can be batched, so they get more room.
MATCH_WINDOW_S = 180
WINDOW_S = {"UPI": MATCH_WINDOW_S, "IMPS": MATCH_WINDOW_S, "NEFT": 6 * 3600, "RTGS": 4 * 3600}
# When both sides carry the same reference (RRN / UTR) the match is certain even if the two
# banks post it days apart (holidays, batches, a date-only statement).
REF_WINDOW_S = 3 * 86400
REVERSAL_WINDOW_S = 7 * 86400


@dataclass
class Resolution:
    pairs: pd.DataFrame                       # debit_uid, credit_uid, src, dst, ts, amount, confidence, method
    cp_node: dict = field(default_factory=dict)   # uid -> counterparty node id (for unpaired rows)
    aliases: dict = field(default_factory=dict)   # identifier -> account
    node_info: dict = field(default_factory=dict)  # node id -> display info


def _date_only(row) -> bool:
    v = getattr(row, "date_only", False)
    return isinstance(v, (bool, np.bool_)) and bool(v)       # NaN (demo-format rows) counts as False


def _window_ok(d, c, conf: float) -> bool:
    dt = abs((c.ts - d.ts).total_seconds())
    if conf >= 0.9:
        return dt <= REF_WINDOW_S
    if _date_only(d) or _date_only(c):
        return d.ts.date() == c.ts.date()
    return dt <= max(WINDOW_S.get(d.mode, MATCH_WINDOW_S), WINDOW_S.get(c.mode, MATCH_WINDOW_S))


def _ref_compatible(a, b) -> tuple[bool, float]:
    if not a or not b or pd.isna(a) or pd.isna(b):
        return True, 0.6
    a, b = str(a), str(b)
    if a == b:
        return True, 1.0
    if len(a) >= 6 and len(b) >= 6 and (a.endswith(b) or b.endswith(a)):
        return True, 0.9
    return False, 0.0


def _ids_compatible(drow, crow) -> bool:
    """Debit row's counterparty identifiers must not contradict the credit account (and vice versa)."""
    for row, other in ((drow, crow.account), (crow, drow.account)):
        strict = getattr(row, "cp_acct_strict", True)
        strict = strict if isinstance(strict, bool) else True     # NaN: a demo-format row
        if strict and isinstance(row.cp_acct, str) and row.cp_acct and row.cp_acct != other:
            return False
        if isinstance(row.cp_acct_last4, str) and row.cp_acct_last4 and not other.endswith(row.cp_acct_last4):
            return False
    return True


def find_reversals(txns: pd.DataFrame) -> list[dict]:
    """Failed or reversed payments: a debit followed (within 7 days, same account, same amount) by a
    credit whose narration says REV/RETURN/REFUND/FAILED and that does not carry a different reference.
    Both rows are left out of the money trail (the money never really moved); the statement itself is
    untouched, so reconciliation still covers them."""
    if not len(txns):
        return []
    from .generic import REVERSAL_RE
    cre = txns[(txns.direction == "C") & txns.narration.astype(str).str.contains(REVERSAL_RE)]
    out, used = [], set()
    for c in cre.itertuples():
        cands = txns[(txns.account == c.account) & (txns.direction == "D") & (txns.amount.round(2) == round(c.amount, 2))
                     & (txns.ts <= c.ts) & ((c.ts - txns.ts).dt.total_seconds() <= REVERSAL_WINDOW_S)]
        for d in cands.sort_values("ts", ascending=False).itertuples():
            if d.uid in used:
                continue
            ok, conf = _ref_compatible(d.ref, c.ref)
            if not ok and not (isinstance(d.ref, str) and d.ref in str(c.narration)):
                continue
            used.add(d.uid)
            out.append({"debit_uid": d.uid, "credit_uid": c.uid, "account": c.account, "amount": c.amount,
                        "debit_ts": d.ts, "credit_ts": c.ts, "narration": c.narration})
            break
    return out


_NUM_RE = re.compile(r"(?<!\d)(\d{6,18})(?!\d)")


def use_known_accounts(txns: pd.DataFrame) -> pd.DataFrame:
    """Narration numbers in real statements are ambiguous: a 12-digit number may be an RRN or an
    account number. Once all statements of a case are loaded we know the case's account numbers:
    a number equal to one of them is that counterparty account, never a reference. The reference
    is then the longest remaining number (or its trailing digits, which match by suffix)."""
    if "cp_acct_strict" not in txns:
        return txns
    known = set(txns.account.unique())
    generic = txns.cp_acct_strict.eq(False)
    if not generic.any():
        return txns
    txns = txns.copy()
    for i in txns.index[generic]:
        r = txns.loc[i]
        nums = _NUM_RE.findall(str(r.narration))
        accts = [n for n in nums if n in known and n != r.account]
        if not accts:
            continue
        txns.at[i, "cp_acct"] = accts[0]
        rest = [n for n in nums if n not in known and not (len(n) == 10 and n[0] in "6789")]
        if r.ref in known or not isinstance(r.ref, str):
            txns.at[i, "ref"] = max(rest, key=len) if rest else None
    return txns


def resolve(txns: pd.DataFrame, decisions: dict | None = None) -> Resolution:
    """decisions: {"confirmed": {(debit_uid, credit_uid), ...}, "rejected": {...}} from officer review.
    Rejected links are never used; confirmed links are used first, whatever the time gap."""
    decisions = decisions or {}
    txns = use_known_accounts(txns)
    rejected = set(map(tuple, decisions.get("rejected", ())))
    confirmed = set(map(tuple, decisions.get("confirmed", ())))
    known = set(txns.account.unique())
    deb = txns[(txns.direction == "D") & txns["mode"].isin(TRANSFER_MODES)]
    cre = txns[(txns.direction == "C") & txns["mode"].isin(TRANSFER_MODES)]
    by_amt: dict[float, list] = {}
    for r in cre.itertuples():
        by_amt.setdefault(round(r.amount, 2), []).append(r)

    cands = []
    for d in deb.itertuples():
        for c in by_amt.get(round(d.amount, 2), []):
            if c.account == d.account or (d.uid, c.uid) in rejected:
                continue
            ok, conf = _ref_compatible(d.ref, c.ref)
            if not ok or not _ids_compatible(d, c) or not _window_ok(d, c, conf):
                continue
            cands.append((conf, -abs((c.ts - d.ts).total_seconds()), d, c))
    # A link is ambiguous when another candidate is just as good for the same debit or credit.
    best_d, best_c, n_d, n_c = {}, {}, {}, {}
    for conf, _, d, c in cands:
        for best, n, k in ((best_d, n_d, d.uid), (best_c, n_c, c.uid)):
            if conf > best.get(k, -1):
                best[k], n[k] = conf, 1
            elif conf == best[k]:
                n[k] += 1
    rows_by_uid = None
    for du, cu in confirmed:
        if rows_by_uid is None:
            rows_by_uid = {r.uid: r for r in txns.itertuples()}
        d, c = rows_by_uid.get(du), rows_by_uid.get(cu)
        if d is not None and c is not None:
            cands.append((2.0, 0, d, c))                  # officer-confirmed: always taken first
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    used_d, used_c, pairs = set(), set(), []
    for conf, _, d, c in cands:
        if d.uid in used_d or c.uid in used_c:
            continue
        used_d.add(d.uid)
        used_c.add(c.uid)
        officer = conf == 2.0
        ambiguous = not officer and (n_d.get(d.uid, 1) > 1 or n_c.get(c.uid, 1) > 1)
        pairs.append({"debit_uid": d.uid, "credit_uid": c.uid, "src": d.account, "dst": c.account,
                      "ts": d.ts, "amount": d.amount, "confidence": 1.0 if officer else conf,
                      "method": "officer_confirmed" if officer else
                      {1.0: "ref", 0.9: "ref_suffix", 0.6: "amount_time"}[conf],
                      "ambiguous": ambiguous, "needs_review": not officer and (conf < 0.9 or ambiguous)})
    pairs_df = pd.DataFrame(pairs)

    # Learn aliases from matched pairs.
    aliases: dict[str, str] = {}
    rows = txns.set_index("uid")
    for p in pairs:
        d, c = rows.loc[p["debit_uid"]], rows.loc[p["credit_uid"]]
        if isinstance(d.cp_vpa, str):
            aliases[f"VPA:{d.cp_vpa}"] = p["dst"]
        if isinstance(c.cp_vpa, str):
            aliases[f"VPA:{c.cp_vpa}"] = p["src"]
        if isinstance(d.cp_acct_last4, str):
            aliases[f"MASK:{d.cp_acct_last4}:{(d.cp_name or '').strip()}"] = p["dst"]
        if isinstance(c.cp_acct_last4, str):
            aliases[f"MASK:{c.cp_acct_last4}:{(c.cp_name or '').strip()}"] = p["src"]

    paired = used_d | used_c
    cp_node, node_info = {}, {}
    for r in txns.itertuples():
        if r.uid in paired:
            continue
        node = _node_for(r, known, aliases)
        cp_node[r.uid] = node
        if node not in node_info:
            node_info[node] = _info(node, r)
    for a in known:
        node_info.setdefault(a, {"kind": "known", "bank": bank_of_account(a)})
    return Resolution(pairs=pairs_df, cp_node=cp_node, aliases=aliases, node_info=node_info)


def _node_for(r, known: set, aliases: dict) -> str:
    if r.mode == "ATM":
        return f"SINK:ATM:{r.atm_id or 'UNKNOWN'}"
    if r.mode == "CHG":
        return "EXT:BANK_CHARGES"
    if isinstance(r.cp_vpa, str):
        sinks = settings.get()["sink_vpas"]
        if r.cp_vpa in sinks:
            return f"SINK:{sinks[r.cp_vpa]}:{r.cp_vpa}"
        if f"VPA:{r.cp_vpa}" in aliases:
            return aliases[f"VPA:{r.cp_vpa}"]
        return f"VPA:{r.cp_vpa}"
    if isinstance(r.cp_acct, str) and r.cp_acct:
        return r.cp_acct if r.cp_acct in known else f"ACCT:{r.cp_acct}"
    if isinstance(r.cp_acct_last4, str):
        key = f"MASK:{r.cp_acct_last4}:{(r.cp_name or '').strip()}"
        return aliases.get(key, key)
    if r.mode == "NEFT":
        return f"EXT:NEFT:{(r.cp_name or 'UNKNOWN').strip()}"
    return f"EXT:UNKNOWN:{r.uid}"


def _info(node: str, r) -> dict:
    if node.startswith("SINK:"):
        return {"kind": "sink", "sink_type": node.split(":")[1], "label": node.split(":", 2)[2]}
    if node.startswith("VPA:"):
        return {"kind": "external", "vpa": r.cp_vpa, "name": r.cp_name, "bank": bank_of_vpa(r.cp_vpa)}
    if node.startswith("ACCT:"):
        return {"kind": "external", "account": r.cp_acct, "name": r.cp_name, "bank": bank_of_account(r.cp_acct)}
    if node.startswith("MASK:"):
        bank = None
        for k, v in BANKS.items():
            if v["name"].upper() in str(r.narration).upper():
                bank = k
        return {"kind": "external", "masked_account": "XXXXXXXX" + r.cp_acct_last4, "name": r.cp_name, "bank": bank}
    return {"kind": "external_other", "name": r.cp_name}


def find_seeds(txns: pd.DataFrame, complaint: dict, exclude: set | None = None) -> dict[str, str]:
    """Map the complaint's fraud transactions to victim debit rows. Returns {debit_uid: case_id}.

    Each statement row is claimed at most once, so two payments of the same amount are two seeds.
    Payments that carry a reference are matched first (they are unambiguous); the rest go to the
    unclaimed row with the same amount closest in time to the reported time. `exclude` holds rows
    already claimed by other complaints.
    """
    v = txns[(txns.account == complaint["victim_account"]) & (txns.direction == "D")]
    claimed = set(exclude or ())
    seeds: dict[str, str] = {}

    def pick(f, with_ref: bool):
        m = v[(v.amount.round(2) == round(f["amount"], 2)) & ~v.uid.isin(claimed)]
        if m.empty:
            return None
        if with_ref:
            ref = str(f["ref"])
            m2 = m[m.ref.astype(str).apply(lambda x: x == ref or (len(x) >= 6 and ref.endswith(x)))]
            if m2.empty:
                return None
            m = m2
        if f.get("ts") is not None and len(m) > 1:
            t = pd.Timestamp(f["ts"])
            m = m.assign(_d=(m.ts - t).abs()).sort_values("_d", kind="stable")
        return m.iloc[0].uid

    frauds = list(complaint["fraud_transactions"])
    leftover = []
    for f in frauds:
        uid = pick(f, True) if f.get("ref") else None
        if uid is None:
            leftover.append(f)
        else:
            claimed.add(uid)
            seeds[uid] = complaint["case_id"]
    for f in leftover:
        uid = pick(f, False)
        if uid is not None:
            claimed.add(uid)
            seeds[uid] = complaint["case_id"]
    return seeds
