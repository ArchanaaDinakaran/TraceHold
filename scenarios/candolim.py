"""Case replica: the Candolim 'Casa De Nicole' mule network (Mumbai Crime Branch, Aug 2026).

NOT real data. A synthetic world that copies the publicly reported operating pattern, scaled down
(real: ~Rs 900 crore, thousands of accounts, 186 linked cases; replica: ~Rs 3-4 crore, ~100 mules, 40 complaints).

Pattern copied from public reporting:
  * 'Banker Panel' software splits each victim credit across many accounts at once (minutes, not hours)
  * masters / supermasters supply accounts; some are CURRENT accounts in shell-firm names, bought aged
    (up to Rs 70,000 each) so they look like established businesses
  * cash-out by ATM withdrawals, angadia couriers (cash, leaves banking) and USDT conversion
  * fraud types: digital arrest (large, several tranches, reported late), WhatsApp DP impersonation, APK
"""
from __future__ import annotations

import json
import math
import random
from datetime import timedelta
from pathlib import Path

from tracehold.generator import World, statement_format

SHELL = ["Overseas", "Impex", "Trading Co", "Enterprises", "Global Traders", "Exim"]


class CandolimWorld(World):
    # ---- Banker Panel: money leaves within minutes
    def _dwell(self, a):
        med = {"L1": 3, "L2": 6, "L3": 9, "COLLECTOR": 12}[a.role]
        mins = self.rng.lognormvariate(math.log(med), 0.5)
        if a.slow:
            mins += self.rng.uniform(3 * 60, 20 * 60)
        return timedelta(minutes=max(1.0, mins))

    def _mule_forward(self, a, ts):
        rng = self.rng
        if a.role != "L1":
            if a.role == "COLLECTOR":
                return self._collector_out(a, ts)
            return super()._mule_forward(a, ts)
        a.scheduled = False
        keep = max(50.0, a.pending * 0.03)                 # 3% commission stays behind
        move = min(a.pending - keep, a.balance - keep)
        a.pending = 0.0
        if move < 500:
            return
        ring = self.rings[a.ring]
        k = min(len(ring["L2"]), rng.randint(5, 9))        # panel fan-out to many accounts at once
        t = ts
        for tgt, amt in zip(rng.sample(ring["L2"], k), self._split(move, k)):
            for dst, x, mode in self._chunks(tgt.acct, amt, ring["structuring"]):
                t += timedelta(seconds=rng.uniform(3, 20))  # software, not a human: seconds apart
                self.schedule(t, "pay", src=a.acct, dst=dst, amount=round(x, 2), mode=mode, mule=True)

    def _collector_out(self, a, ts):
        rng = self.rng
        a.scheduled = False
        move = min(a.pending * 0.98, a.balance - 50)
        a.pending = 0.0
        if move < 500:
            return
        plan = self._atm_chunks(move * rng.uniform(0.3, 0.45))          # ATM + angadia cash
        rest = move - sum(x[1] for x in plan)
        crypto = [k for k in self.ext if k.startswith("SINK:CRYPTO")]   # USDT via P2P
        plan += [(rng.choice(crypto), x, "UPI") for x in self._split_max(rest, 100000)]
        t = ts
        for dst, amt, mode in plan:
            t += timedelta(seconds=rng.uniform(20, 120))
            self.schedule(t, "pay", src=a.acct, dst=dst, amount=round(amt, 2), mode=mode, mule=True)

    # ---- purchased aged current accounts that look like real businesses
    def make_shell_current(self, ring_id: int, role: str, n: int):
        rng = self.rng
        ring = self.rings[ring_id]
        for a in rng.sample(ring[role], n):
            a.name = f"{a.name.split()[1]} {rng.choice(SHELL)}"
            a.open_date = self.start - timedelta(days=rng.uniform(400, 1200))
            a.opening_balance = a.balance = round(rng.uniform(8000, 40000), 2)
            payers = rng.sample(self.individuals, 36)                     # trading history before the fraud
            for i, p in enumerate(payers):
                t = self.start + timedelta(days=rng.uniform(0, 12), hours=rng.uniform(9, 19))
                self.schedule(t, "pay", src=p.acct, dst=a.acct,
                              amount=float(rng.choice([1200, 2500, 4000, 6500, 9000])), mode="UPI")
            a.shell = True

    def _mule_received(self, a, amount, ts):
        if ts < self.start + timedelta(days=14) and getattr(a, "shell", False):
            return                                         # history credits sit there (normal business)
        super()._mule_received(a, amount, ts)

    # ---- victims pay round sums: a person told to "transfer 2 lakh for verification" sends 2,00,000,
    #      not 1,98,437.52. Unit grows with the amount, as people round bigger sums more coarsely.
    def _split(self, total: float, k: int) -> list[float]:
        unit = 5000 if total >= 200000 else 1000 if total >= 20000 else 100
        units = max(k, round(total / unit))
        w = [self.rng.uniform(0.5, 1.5) for _ in range(k)]
        s = sum(w)
        parts = [max(1, round(units * x / s)) for x in w]
        parts[-1] = max(1, units - sum(parts[:-1]))
        return [float(p * unit) for p in parts]

    # ---- complaints: digital-arrest victims report late
    def add_typed_case(self, case_id, ring_id, day, kind):
        rng = self.rng
        if kind == "digital_arrest":
            total, tr = rng.uniform(300000, 1500000), rng.randint(2, 4)
        elif kind == "apk":
            total, tr = rng.uniform(60000, 400000), rng.randint(1, 3)
        else:                                              # whatsapp_dp
            total, tr = rng.uniform(20000, 150000), 1
        self.add_case(case_id, ring_id, day, round(total, -2), tranches=tr)
        c = self.cases[-1]
        c["fraud_type"] = kind
        late = {"digital_arrest": (6, 48), "apk": (1, 12), "whatsapp_dp": (0.5, 6)}[kind]
        c["complaint_ts"] = c["tranches"][-1]["ts"] + timedelta(hours=rng.uniform(*late))


# NCRP acknowledgement numbers: 14 digits, beginning with the two-digit state code of the complainant
# (Census/LGD codes). Victims of a national panel are spread across states; the rest is a running number.
STATE_CODES = {"27": 0.30, "29": 0.15, "33": 0.12, "36": 0.10, "07": 0.10, "30": 0.08, "24": 0.08, "32": 0.07}


def ack_no(w: "CandolimWorld", c: dict) -> str:
    rng = w.ack_rng
    state = rng.choices(list(STATE_CODES), weights=list(STATE_CODES.values()))[0]
    return state + str(c["complaint_ts"].year)[2:] + f"{rng.randint(0, 10**10 - 1):010d}"


def build(out_dir: str | Path, seed: int = 26) -> CandolimWorld:
    out = Path(out_dir)
    w = CandolimWorld(seed=seed, n_individuals=2500, n_merchants=60)
    w.ack_rng = random.Random(seed + 1)      # separate stream: acknowledgement numbers don't change the world
    for r in (1, 2, 3):                                     # three 'master' networks under one panel
        w.add_ring(r, n_l1=6, n_l2=14, n_l3=8, n_coll=4, structuring=(r != 3))
        w.make_shell_current(r, "L1", 2)
        w.make_shell_current(r, "L2", 3)
    kinds = ["digital_arrest"] * 10 + ["apk"] * 14 + ["whatsapp_dp"] * 16
    w.rng.shuffle(kinds)
    for i, kind in enumerate(kinds, 1):
        w.add_typed_case(f"CDL-{i:02d}", ring_id=(i % 3) + 1, day=15 + w.rng.uniform(0, 12), kind=kind)
    w.run()
    for c in w.cases:   # a payment that never executed (e.g. beneficiary not yet open) is not in any complaint
        c["tranches"] = [t for t in c["tranches"] if t.get("ref")]
        c["total"] = round(sum(t["amount"] for t in c["tranches"]), 2)
    w.cases = [c for c in w.cases if c["tranches"]]
    w.write_ground_truth(out / "ground_truth")

    victims = [c["victim"] for c in w.cases]
    mules = {k: [a.acct for r in w.rings.values() for a in r[k]] for k in ("L1", "L2", "L3", "COLLECTOR")}
    batches = {"batch1": victims + mules["L1"] + mules["L2"],     # first statements police get
               "batch2": mules["L3"] + mules["COLLECTOR"]}          # what the recommender should ask for
    for b, accts in batches.items():
        for acct in dict.fromkeys(accts):
            a = w.accounts[acct]
            w.export_statement(acct, out / "statements" / b / f"{a.bank}_{acct}.{statement_format(w, a)}")
    cdir = out / "complaints"
    cdir.mkdir(parents=True, exist_ok=True)
    for c in w.cases:
        (cdir / f"{c['case_id']}.json").write_text(json.dumps({
            "case_id": c["case_id"], "ack_no": ack_no(w, c),
            "victim_account": c["victim"], "fraud_type": c["fraud_type"],
            "complaint_ts": c["complaint_ts"].isoformat(timespec="seconds"),
            "fraud_transactions": [{"ref": t.get("ref"), "amount": t["amount"],
                                    "ts": t["ts"].isoformat(timespec="seconds")} for t in c["tranches"]]},
            indent=2), encoding="utf-8")
    return w
