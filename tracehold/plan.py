"""Hold planner: lien list, prospective holds, minimum-cost vertex cut,
next-request recommender, delay-cost curve and multi-victim apportionment.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import networkx as nx
import pandas as pd
from networkx.algorithms.flow import edmonds_karp

from . import settings
from .trace import RULES, bands, trace, trace_all_rules


def _P() -> dict:
    return settings.get()["plan"]


@dataclass
class Plan:
    as_of: datetime
    rule: str
    liens: pd.DataFrame
    prospective: pd.DataFrame
    cut: dict
    next_requests: pd.DataFrame
    curve: pd.DataFrame
    apportionment: pd.DataFrame
    summary: dict
    results: dict


def _layers(edges, victims) -> dict:
    """Hop distance from the victim for each node that received victim money."""
    first = {}
    for ts, src, dst, case, amt in sorted(edges):
        if src in victims:
            first.setdefault(dst, 1)
        elif src in first:
            first.setdefault(dst, first[src] + 1)
    return first


def _p_still_there(dwell_min, delay_min) -> float:
    """Chance the money is still in the account after `delay_min`, treating the account's median
    dwell time as the half-life. Unknown dwell falls back to a configured default."""
    if dwell_min is None or (isinstance(dwell_min, float) and math.isnan(dwell_min)) or dwell_min <= 0:
        return _P()["default_p_still_there"]
    return math.exp(-math.log(2) * delay_min / dwell_min)


def make_plan(events, stmts, seeds, victims, det: pd.DataFrame, res, as_of: datetime | None = None,
              rule: str = "proportional", response_delay_min: float | None = None, frontier_is_sink: bool = True,
              curve_hours: float | None = None, curve_step_min: float | None = None) -> Plan:
    P = _P()
    response_delay_min = P["response_delay_min"] if response_delay_min is None else response_delay_min
    curve_hours = P["curve_hours"] if curve_hours is None else curve_hours
    curve_step_min = P["curve_step_min"] if curve_step_min is None else curve_step_min
    victims = set(victims)
    R = trace_all_rules(events, stmts, seeds, until=as_of, victims=victims)
    sel = R[rule]
    B = bands(R, victims).set_index("account")
    D = det.set_index("account")
    layers = _layers(sel.edges, victims)

    # ---------------------------------------------------------- lien list
    rows = []
    for a, comp in sel.holdings.items():
        if a in victims:
            continue
        hold = round(sum(comp.values()), 2)
        if hold < P["min_lien"]:
            continue
        d = D.loc[a] if a in D.index else None
        guard = bool(d.business_guard) if d is not None else False
        dwell = d.median_dwell_min if d is not None else None
        p = _p_still_there(dwell, response_delay_min)
        bmin, bmax = (B.loc[a, "band_min"], B.loc[a, "band_max"]) if a in B.index else (hold, hold)
        if guard:
            action = (f"Amount-only lien of ₹{hold:,.2f}. Do NOT debit-freeze: business/nodal account, holder not "
                      "a suspect. If it was paid for goods, consider tracing to the goods instead (cf. Malabar Gold, Delhi HC).")
        else:
            action = f"Lien of ₹{hold:,.2f} (traced disputed amount)."
        if bmin < P["min_lien"]:
            action += " Contested: ₹0 remains under the taint-first rule; seek Magistrate's order (s.107 BNSS)."
        rows.append({
            "account": a, "bank": stmts[a].bank if a in stmts else None,
            "holder": stmts[a].holder if a in stmts else "", "layer": layers.get(a),
            "hold_amount": hold, "band_min": bmin, "band_max": bmax, "balance_now": sel.balances.get(a),
            "per_case": {k: round(v, 2) for k, v in comp.items()},
            "risk": d.risk if d is not None else "UNKNOWN", "score": int(d.score) if d is not None else None,
            "business_guard": guard, "median_dwell_min": dwell,
            "p_still_there": round(p, 3), "expected_recoverable": round(hold * p, 2),
            "action": action, "reasons": d.reasons if d is not None else "",
        })
    liens = pd.DataFrame(rows)
    if len(liens):
        # Uncontested holds on suspected mules first; protected businesses and holds that drop to
        # ₹0 under some rule go last (amount-only, via Magistrate), whatever their size.
        liens["_tier"] = liens.business_guard.astype(int) * 2 + (liens.band_min < P["min_lien"]).astype(int)
        liens = liens.sort_values(["_tier", "expected_recoverable"], ascending=[True, False]) \
            .drop(columns="_tier").reset_index(drop=True)
        liens.insert(0, "priority", range(1, len(liens) + 1))
        tot = liens.expected_recoverable.sum()
        liens["cumulative_share"] = (liens.expected_recoverable.cumsum() / tot).round(3) if tot else 0

    # ---------------------------------------------------------- prospective holds
    prows = []
    for a, rec in sel.received.items():
        if a in victims or a not in D.index:
            continue
        d = D.loc[a]
        got, held = sum(rec.values()), sum(sel.holdings.get(a, {}).values())
        short = round(got - held, 2)
        # The traced money decides; the mule score only annotates. A low score is not proof of
        # innocence, and a high score is not proof of guilt.
        if short < P["min_prospective_shortfall"] or d.business_guard:
            continue
        layer = layers.get(a)
        note = ("SOP: prospective hold on first-layer mule account for the shortfall."
                if layer == 1 else
                "Consider prospective hold; SOP intends it mainly for first-layer accounts. Confirm with IO.")
        if d.risk == "LOW":
            note += " Low mule-risk score: verify the holder's role before requesting."
        prows.append({"account": a, "bank": stmts[a].bank, "holder": stmts[a].holder, "layer": layer,
                      "victim_money_received": round(got, 2), "still_held": round(held, 2),
                      "shortfall": short, "risk": d.risk, "note": note})
    prospective = pd.DataFrame(prows).sort_values(["layer", "shortfall"], ascending=[True, False]) \
        if prows else pd.DataFrame()

    # ---------------------------------------------------------- min-cost vertex cut
    cut = _min_cut(events, sel, D, stmts, victims, liens, frontier_is_sink, as_of)

    # ---------------------------------------------------------- next-request recommender
    nrows = []
    fr = {r: R[r].to_frontier for r in RULES}
    for node, comp in sel.to_frontier.items():
        amt = sum(comp.values())
        if amt < P["min_frontier_amount"]:
            continue
        info = res.node_info.get(node, {})
        senders = sorted({e[1] for e in sel.edges if e[2] == node})
        guarded = {a for a in senders if a in D.index and D.loc[a].business_guard}
        if senders and set(senders) <= guarded:
            continue   # onward business payments (e.g. jeweller paying its supplier) are not pursued
        firsts = [e[0] for e in sel.edges if e[2] == node]
        band = [sum(fr[r].get(node, {}).values()) for r in RULES]
        ident = info.get("vpa") or info.get("account") or info.get("masked_account") or node
        nrows.append({"node": node, "identifier": ident, "name_seen": info.get("name"),
                      "bank": info.get("bank"), "victim_money_sent": round(amt, 2),
                      "band_min": round(min(band), 2), "band_max": round(max(band), 2),
                      "per_case": {k: round(v, 2) for k, v in comp.items()},
                      "first_seen": min(firsts) if firsts else None, "from_accounts": ", ".join(senders),
                      "request": "s.94 BNSS: statement + KYC + linked accounts/VPAs + login IP/device for "
                                 f"{ident} from {min(firsts):%d-%m-%Y} onward" if firsts else ""})
    next_requests = pd.DataFrame(nrows).sort_values("victim_money_sent", ascending=False).reset_index(drop=True) \
        if nrows else pd.DataFrame()

    # ---------------------------------------------------------- delay-cost curve (per case)
    frames = []
    by_case = defaultdict(dict)
    for uid, case in seeds.items():
        by_case[case][uid] = case
    seed_ts = {e.debit_uid: e.ts for e in events.itertuples() if e.debit_uid in seeds}
    for case, cseeds in sorted(by_case.items()):
        t0 = min(seed_ts[u] for u in cseeds if u in seed_ts)
        cps = [t0 + timedelta(minutes=curve_step_min * i)
               for i in range(int(curve_hours * 60 / curve_step_min) + 1)]
        full = trace(events, stmts, cseeds, rule, checkpoints=cps, victims=victims)
        c = pd.DataFrame(full.curve)
        c.insert(0, "case_id", case)
        c["hours_after_first_fraud"] = ((c.ts - t0).dt.total_seconds() / 3600).round(2)
        c["recoverable_share"] = (c.held_in_known_accounts / c.victim_money_moved.where(c.victim_money_moved > 0)).round(3)
        frames.append(c)
    curve = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    # ---------------------------------------------------------- apportionment
    arows = []
    for case, amt in sel.seeded.items():
        held = sum(c.get(case, 0) for a, c in sel.holdings.items() if a not in victims)
        arows.append({"case_id": case, "victim_loss": round(amt, 2), "traced_and_holdable": round(held, 2),
                      "share_of_loss": round(held / amt, 3) if amt else 0})
    apportionment = pd.DataFrame(arows).sort_values("case_id")

    summary = {
        "as_of": str(as_of) if as_of else "end of statements", "rule": rule,
        "victim_loss_total": round(sum(sel.seeded.values()), 2),
        "holdable_now": round(liens.hold_amount.sum(), 2) if len(liens) else 0,
        "expected_recoverable_after_delay": round(liens.expected_recoverable.sum(), 2) if len(liens) else 0,
        "response_delay_min": response_delay_min,
        "cashed_out": round(sum(sum(v.values()) for v in sel.to_sinks.values()), 2),
        "left_to_unknown_accounts": round(sum(sum(v.values()) for v in sel.to_frontier.values()), 2),
        "conservation_gap": sel.conservation_gap(victims),
        "accounts_to_lien": int(len(liens)), "prospective_holds": int(len(prospective)),
        "cut_accounts": cut.get("accounts", []), "next_requests": int(len(next_requests)),
        "holdable_by_rule": {r: round(R[r].total_held(victims), 2) for r in RULES},
    }
    return Plan(as_of=as_of, rule=rule, liens=liens, prospective=prospective, cut=cut,
                next_requests=next_requests, curve=curve, apportionment=apportionment,
                summary=summary, results=R)


def _min_cut(events, sel, D, stmts, victims, liens, frontier_is_sink, as_of) -> dict:
    """Cheapest set of accounts whose holds block every route victim money can still take from
    where it sits now to cash-out (and, optionally, to accounts outside our data).

    The graph is time-respecting: a hop A->B at time t is only a route if victim money had already
    reached A by t, and nothing after `as_of` is used (in a replay those hops have not happened yet).
    Arrival times start from the trail the tracer found and then follow later hops out of suspected
    accounts, so routes the money *could* have taken are included, but never a route that closed
    before the money got there.

    Node splitting: account n -> (n,'in') -> (n,'out') with capacity = cost of holding n.
    Original edges get infinite capacity, so only accounts can be cut. Capacity is a holding
    COST, not a money amount: using money as capacity would find the cut with the least money
    in it, which is the opposite of what we want.
    """
    P = _P()
    cost_by_risk = {"HIGH": P["cost_high_risk"], "MEDIUM": P["cost_medium_risk"]}
    risky = set(D.index[D.risk.isin(["HIGH", "MEDIUM"])])
    holders = set(liens.account[~liens.business_guard]) if len(liens) else set()
    if not holders:
        return {"accounts": [], "cost": 0, "note": "No victim money currently held outside guarded accounts."}

    # earliest time victim money reached each account (from the traced trail)
    arrival: dict = {}
    taint_hops = set()
    for ts, src, dst, _case, _amt in sel.edges:
        taint_hops.add((src, dst))
        if dst not in arrival or ts < arrival[dst]:
            arrival[dst] = ts
    for h in holders:
        arrival.setdefault(h, None)                  # holds victim money now; arrival time unknown -> always open

    route = set()
    for e in events.sort_values("ts").itertuples():
        if e.kind == "IN" or e.src in victims:
            continue
        if as_of is not None and e.ts > as_of:
            break
        if e.src not in arrival:
            continue
        t_in = arrival[e.src]
        if t_in is not None and e.ts < t_in:
            continue                                  # this hop happened before victim money got here
        if e.src in risky or (e.src, e.dst) in taint_hops:
            route.add((e.src, e.dst))
            if e.dst not in arrival or (arrival[e.dst] is not None and e.ts < arrival[e.dst]):
                arrival[e.dst] = e.ts

    def cost(n):
        if n in victims:
            return None
        if str(n).startswith("SINK:"):
            return None
        if n in D.index:
            d = D.loc[n]
            if d.business_guard:
                return P["cost_guarded"]
            return cost_by_risk.get(d.risk, P["cost_low_risk"])
        return P["cost_unknown_external"]

    G = nx.DiGraph()
    nodes = {x for e in route for x in e} | holders
    for n in nodes:
        c = cost(n)
        if c is None:
            G.add_edge((n, "in"), (n, "out"))            # uncuttable
        else:
            G.add_edge((n, "in"), (n, "out"), capacity=c)
    for u, v in route:
        G.add_edge((u, "out"), (v, "in"))
    for h in holders:
        G.add_edge("S", (h, "in"))
    sinks = [n for n in nodes if str(n).startswith("SINK:")]
    if frontier_is_sink:
        sinks += [n for n in nodes if n not in stmts and not str(n).startswith("SINK:") and n not in victims]
    for s in sinks:
        G.add_edge((s, "out"), "T")
    if not sinks or not nx.has_path(G, "S", "T"):
        return {"accounts": [], "cost": 0, "note": "No observed route from current holdings to cash-out."}
    value, (reach, _) = nx.minimum_cut(G, "S", "T", flow_func=edmonds_karp)
    cut_nodes = sorted({n for (n, side) in [x for x in reach if isinstance(x, tuple)]
                        if side == "in" and (n, "out") not in reach})
    detail = []
    for n in cut_nodes:
        detail.append({"account": n, "known": n in stmts, "holds_money_now": n in holders,
                       "risk": D.loc[n].risk if n in D.index else "UNKNOWN", "cost": cost(n)})
    return {"accounts": cut_nodes, "cost": value, "detail": detail,
            "note": "Prospective holds on these accounts block every route seen so far from current "
                    "holdings to cash-out" + (" or to accounts outside our data." if frontier_is_sink else ".")}
