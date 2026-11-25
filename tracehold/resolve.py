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

from dataclasses import dataclass, field

import pandas as pd

from .banks import BANKS, SINK_VPAS, bank_of_account, bank_of_vpa

MATCH_WINDOW_S = 180


@dataclass
class Resolution:
    pairs: pd.DataFrame                       # debit_uid, credit_uid, src, dst, ts, amount, confidence, method
    cp_node: dict = field(default_factory=dict)   # uid -> counterparty node id (for unpaired rows)
    aliases: dict = field(default_factory=dict)   # identifier -> account
    node_info: dict = field(default_factory=dict)  # node id -> display info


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
        if isinstance(row.cp_acct, str) and row.cp_acct and row.cp_acct != other:
            return False
        if isinstance(row.cp_acct_last4, str) and row.cp_acct_last4 and not other.endswith(row.cp_acct_last4):
            return False
    return True


def resolve(txns: pd.DataFrame) -> Resolution:
    known = set(txns.account.unique())
    deb = txns[(txns.direction == "D") & txns["mode"].isin(["UPI", "IMPS", "NEFT"])]
    cre = txns[(txns.direction == "C") & txns["mode"].isin(["UPI", "IMPS", "NEFT"])]
    by_amt: dict[float, list] = {}
    for r in cre.itertuples():
        by_amt.setdefault(round(r.amount, 2), []).append(r)

    cands = []
    for d in deb.itertuples():
        for c in by_amt.get(round(d.amount, 2), []):
            if c.account == d.account:
                continue
            if abs((c.ts - d.ts).total_seconds()) > MATCH_WINDOW_S:
                continue
            ok, conf = _ref_compatible(d.ref, c.ref)
            if not ok or not _ids_compatible(d, c):
                continue
            cands.append((conf, -abs((c.ts - d.ts).total_seconds()), d, c))
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    used_d, used_c, pairs = set(), set(), []
    for conf, _, d, c in cands:
        if d.uid in used_d or c.uid in used_c:
            continue
        used_d.add(d.uid)
        used_c.add(c.uid)
        pairs.append({"debit_uid": d.uid, "credit_uid": c.uid, "src": d.account, "dst": c.account,
                      "ts": d.ts, "amount": d.amount, "confidence": conf,
                      "method": {1.0: "ref", 0.9: "ref_suffix", 0.6: "amount_time"}[conf]})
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
        if r.cp_vpa in SINK_VPAS:
            return f"SINK:{SINK_VPAS[r.cp_vpa]}:{r.cp_vpa}"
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


def find_seeds(txns: pd.DataFrame, complaint: dict) -> dict[str, str]:
    """Map the complaint's fraud transactions to victim debit rows. Returns {debit_uid: case_id}."""
    v = txns[(txns.account == complaint["victim_account"]) & (txns.direction == "D")]
    seeds = {}
    for f in complaint["fraud_transactions"]:
        m = v[(v.amount.round(2) == round(f["amount"], 2))]
        if f.get("ref"):
            m2 = m[m.ref.astype(str).apply(lambda x: x == f["ref"] or (len(x) >= 6 and f["ref"].endswith(x)))]
            m = m2 if len(m2) else m
        if len(m):
            seeds[m.iloc[0].uid] = complaint["case_id"]
    return seeds
