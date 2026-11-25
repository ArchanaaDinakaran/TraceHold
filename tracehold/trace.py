"""Tainted-fund tracing.

Replays every resolved transaction in time order and tracks, for each account,
how much of each victim's money it holds. Four accounting rules:

  fifo          Clayton's case: the oldest money in the account leaves first.
  proportional  Pro rata: each payment out carries the account's current mix.
  libr          Lowest Intermediate Balance Rule, claimant-favourable form:
                the holder is presumed to spend their own (clean) money first,
                and tainted money can never exceed the lowest balance reached
                since it arrived (later clean deposits never refill it).
                This is the MAXIMUM the law will let a victim claim.
  taint_first   Tainted money leaves first. The MINIMUM claim.

Running all four gives a [min, max] band for every account. The hold amount
uses the rule the investigator selects; the band shows how robust it is.

Invariant (tested): victim money is conserved. At any time,
  held in known accounts + sent to sinks + sent to unknown (frontier) accounts
  = total victim money that has left the victims' accounts.
"""
from __future__ import annotations

from collections import deque, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from .resolve import Resolution

RULES = ("fifo", "proportional", "libr", "taint_first")
CLEAN = "clean"
EPS = 0.005


# ------------------------------------------------------------------ pools
class Pool:
    def __init__(self, opening: float):
        self.amt: dict[str, float] = defaultdict(float)
        if opening > 0:
            self.amt[CLEAN] = opening

    @property
    def total(self) -> float:
        return sum(self.amt.values())

    def taint(self) -> dict[str, float]:
        return {k: v for k, v in self.amt.items() if k != CLEAN and v > EPS}

    def credit(self, comp: dict[str, float]):
        for k, v in comp.items():
            self.amt[k] += v

    def _take(self, keys, amount) -> dict[str, float]:
        out, rest = {}, amount
        avail = sum(self.amt[k] for k in keys)
        if avail <= EPS or rest <= EPS:
            return out
        take = min(rest, avail)
        for k in keys:
            share = take * self.amt[k] / avail
            if share > 0:
                out[k] = share
                self.amt[k] -= share
        return out

    def debit(self, amount: float) -> dict[str, float]:
        raise NotImplementedError


class ProportionalPool(Pool):
    def debit(self, amount):
        return self._take(list(self.amt), amount)


class CleanFirstPool(Pool):           # LIBR (max claim)
    def debit(self, amount):
        out = self._take([CLEAN], amount)
        rest = amount - sum(out.values())
        if rest > EPS:
            for k, v in self._take([k for k in self.amt if k != CLEAN], rest).items():
                out[k] = out.get(k, 0) + v
        return out


class TaintFirstPool(Pool):           # min claim
    def debit(self, amount):
        out = self._take([k for k in self.amt if k != CLEAN], amount)
        rest = amount - sum(out.values())
        if rest > EPS:
            for k, v in self._take([CLEAN], rest).items():
                out[k] = out.get(k, 0) + v
        return out


class FifoPool(Pool):
    def __init__(self, opening):
        super().__init__(0)
        self.lots: deque = deque()
        if opening > 0:
            self.lots.append([opening, CLEAN])

    @property
    def total(self):
        return sum(l[0] for l in self.lots)

    def taint(self):
        t = defaultdict(float)
        for a, k in self.lots:
            if k != CLEAN:
                t[k] += a
        return {k: v for k, v in t.items() if v > EPS}

    def credit(self, comp):
        for k, v in comp.items():
            if v > 0:
                self.lots.append([v, k])

    def debit(self, amount):
        out, rest = defaultdict(float), amount
        while rest > EPS and self.lots:
            lot = self.lots[0]
            take = min(lot[0], rest)
            out[lot[1]] += take
            lot[0] -= take
            rest -= take
            if lot[0] <= EPS:
                self.lots.popleft()
        return dict(out)


POOLS = {"fifo": FifoPool, "proportional": ProportionalPool, "libr": CleanFirstPool, "taint_first": TaintFirstPool}


# ------------------------------------------------------------------ events
def build_events(txns: pd.DataFrame, res: Resolution) -> pd.DataFrame:
    """One event per real-world movement: X (known->known), OUT (known->other), IN (other->known)."""
    rows = txns.set_index("uid")
    ev = []
    paired = set()
    for p in res.pairs.itertuples() if len(res.pairs) else []:
        paired.update((p.debit_uid, p.credit_uid))
        d = rows.loc[p.debit_uid]
        ev.append({"ts": p.ts, "rank": 1, "row_no": d.row_no, "kind": "X", "src": p.src, "dst": p.dst,
                   "amount": p.amount, "debit_uid": p.debit_uid, "credit_uid": p.credit_uid})
    for r in txns.itertuples():
        if r.uid in paired:
            continue
        node = res.cp_node[r.uid]
        if r.direction == "D":
            ev.append({"ts": r.ts, "rank": 2, "row_no": r.row_no, "kind": "OUT", "src": r.account, "dst": node,
                       "amount": r.amount, "debit_uid": r.uid, "credit_uid": None})
        else:
            ev.append({"ts": r.ts, "rank": 0, "row_no": r.row_no, "kind": "IN", "src": node, "dst": r.account,
                       "amount": r.amount, "debit_uid": None, "credit_uid": r.uid})
    return pd.DataFrame(ev).sort_values(["ts", "rank", "row_no"]).reset_index(drop=True)


@dataclass
class TraceResult:
    rule: str
    as_of: datetime | None
    holdings: dict          # account -> {case: amount}
    balances: dict          # account -> balance
    received: dict          # account -> {case: amount received in total}
    edges: list             # (ts, src, dst, case, amount)
    to_sinks: dict          # node -> {case: amount}
    to_frontier: dict       # node -> {case: amount}
    seeded: dict            # case -> amount that left victim accounts
    curve: list = field(default_factory=list)
    mismatches: list = field(default_factory=list)

    def total_held(self, exclude=()) -> float:
        return sum(sum(v.values()) for a, v in self.holdings.items() if a not in exclude)

    def conservation_gap(self, victims=()) -> float:
        held = self.total_held(exclude=victims)
        sent = sum(sum(v.values()) for v in self.to_sinks.values()) + \
            sum(sum(v.values()) for v in self.to_frontier.values())
        return round(sum(self.seeded.values()) - held - sent, 2)


def trace(events: pd.DataFrame, stmts: dict, seeds: dict[str, str], rule: str = "proportional",
          until: datetime | None = None, checkpoints: list[datetime] | None = None,
          victims: set | None = None) -> TraceResult:
    Pool_ = POOLS[rule]
    pools = {a: Pool_(s.opening_balance) for a, s in stmts.items()}
    received = defaultdict(lambda: defaultdict(float))
    to_sinks = defaultdict(lambda: defaultdict(float))
    to_frontier = defaultdict(lambda: defaultdict(float))
    seeded = defaultdict(float)
    edges, curve, mism = [], [], []
    victims = victims or set()
    cps = sorted(checkpoints or [])
    ci = 0

    def snapshot(t):
        held = sum(sum(p.taint().values()) for a, p in pools.items() if a not in victims)
        sk = sum(sum(v.values()) for v in to_sinks.values())
        fr = sum(sum(v.values()) for v in to_frontier.values())
        curve.append({"ts": t, "victim_money_moved": round(sum(seeded.values()), 2),
                      "held_in_known_accounts": round(held, 2), "cashed_out": round(sk, 2),
                      "left_to_unknown_accounts": round(fr, 2)})

    for e in events.itertuples():
        while ci < len(cps) and cps[ci] < e.ts:
            snapshot(cps[ci])
            ci += 1
        if until is not None and e.ts > until:
            break
        comp = None
        if e.kind in ("X", "OUT"):
            pool = pools[e.src]
            if pool.total + EPS < e.amount:
                mism.append((e.ts, e.src, round(e.amount - pool.total, 2)))
            comp = pool.debit(e.amount)
            short = e.amount - sum(comp.values())
            if short > EPS:
                comp[CLEAN] = comp.get(CLEAN, 0) + short
            if e.debit_uid in seeds:                        # victim money enters the trail
                case = seeds[e.debit_uid]
                comp = {case: e.amount}
                seeded[case] += e.amount
        else:
            comp = {CLEAN: e.amount}
        tainted = {k: v for k, v in comp.items() if k != CLEAN and v > EPS}
        if e.kind in ("X", "IN"):
            pools[e.dst].credit(comp)
            for k, v in tainted.items():
                received[e.dst][k] += v
        else:
            bucket = to_sinks if str(e.dst).startswith("SINK:") else to_frontier
            for k, v in tainted.items():
                bucket[e.dst][k] += v
        for k, v in tainted.items():
            edges.append((e.ts, e.src, e.dst, k, round(v, 2)))
    while ci < len(cps):
        snapshot(cps[ci])
        ci += 1

    return TraceResult(
        rule=rule, as_of=until,
        holdings={a: {k: round(v, 2) for k, v in p.taint().items()} for a, p in pools.items() if p.taint()},
        balances={a: round(p.total, 2) for a, p in pools.items()},
        received={a: dict(v) for a, v in received.items()},
        edges=edges, to_sinks={k: dict(v) for k, v in to_sinks.items()},
        to_frontier={k: dict(v) for k, v in to_frontier.items()},
        seeded=dict(seeded), curve=curve, mismatches=mism)


def trace_all_rules(events, stmts, seeds, until=None, checkpoints=None, victims=None) -> dict[str, TraceResult]:
    return {r: trace(events, stmts, seeds, r, until, checkpoints, victims) for r in RULES}


def bands(results: dict[str, TraceResult], victims=()) -> pd.DataFrame:
    """Per-account min/max of victim money held across all rules."""
    accts = set()
    for r in results.values():
        accts |= set(r.holdings)
    rows = []
    for a in accts - set(victims):
        vals = {rule: sum(res.holdings.get(a, {}).values()) for rule, res in results.items()}
        rows.append({"account": a, **{f"held_{k}": round(v, 2) for k, v in vals.items()},
                     "band_min": round(min(vals.values()), 2), "band_max": round(max(vals.values()), 2)})
    cols = ["account", *[f"held_{k}" for k in results], "band_min", "band_max"]
    return pd.DataFrame(rows, columns=cols)
