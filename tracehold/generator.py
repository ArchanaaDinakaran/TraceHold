"""Synthetic transaction world with labeled mule rings.

Simulates ~30 days of an Indian retail banking population across four fictional
banks: salaries, rent, UPI spends, P2P, ATM use, merchants, a payment-aggregator
nodal account, and mule rings that receive victim money and launder it through
fan-out, layering, fan-in, structuring, small cycles and cash-out (ATM, crypto,
wallet, jewellery purchase).

Everything is fictional. The ground-truth ledger and account labels are written
alongside bank-format statements, so detection and tracing can be evaluated.
"""
from __future__ import annotations

import csv
import heapq
import json
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .banks import BANKS, SINK_VPAS, COLUMNS, narration, write_row

FIRST = ["Arun", "Priya", "Karthik", "Divya", "Suresh", "Lakshmi", "Vignesh", "Meena", "Rahul", "Anitha",
         "Senthil", "Kavya", "Murugan", "Deepa", "Ganesh", "Revathi", "Prakash", "Nandhini", "Ramesh", "Sowmya",
         "Ajay", "Harini", "Bala", "Janani", "Dinesh", "Keerthi", "Manoj", "Pooja", "Saravanan", "Swathi",
         "Imran", "Fathima", "Joseph", "Mary", "Rohit", "Sneha", "Vikram", "Aishwarya", "Naveen", "Gayathri"]
LAST = ["Kumar", "Raman", "Subramanian", "Iyer", "Pillai", "Natarajan", "Sundaram", "Krishnan", "Murthy",
        "Rajan", "Selvam", "Pandian", "Shankar", "Babu", "Khan", "Thomas", "Reddy", "Nair", "Menon", "Das"]
CITIES = ["CHN", "MDU", "CBE", "TRY", "SLM", "VLR", "TNV"]
CITY_NAMES = {"CHN": "Chennai", "MDU": "Madurai", "CBE": "Coimbatore", "TRY": "Trichy",
              "SLM": "Salem", "VLR": "Vellore", "TNV": "Tirunelveli"}
EXT_MERCHANTS = [("FRESHKART", "freshkart@kaveri"), ("ZIPRIDE", "zipride.pay@vaigai"),
                 ("MEDIPLUS PHARMA", "mediplus@palar"), ("CINEMAX TICKETS", "cinemax@tamira"),
                 ("TN EB BILL", "tneb.bill@kaveri"), ("JIOFAST RECHARGE", "jiofast@vaigai"),
                 ("ANNAPOORNA HOTEL", "annapoorna@palar"), ("CITY FUEL", "cityfuel@tamira")]
EMPLOYERS = ["ACME INFRA PVT LTD", "KOVAI TEXTILES LTD", "SUNRISE SOFTWARE", "DELTA LOGISTICS",
             "GOVT OF TN SALARY", "METRO HOSPITALS"]


@dataclass
class Account:
    acct: str
    bank: str
    name: str
    vpa: str
    phone: str
    open_date: datetime
    kind: str                 # individual | merchant | nodal | mule
    opening_balance: float
    ring: int | None = None
    role: str | None = None   # L1 | L2 | L3 | COLLECTOR (mules only)
    balance: float = 0.0
    pending: float = 0.0
    scheduled: bool = False
    slow: bool = False


@dataclass(order=True)
class Event:
    ts: datetime
    seq: int
    kind: str = field(compare=False)
    payload: dict = field(compare=False)


class World:
    def __init__(self, seed: int = 7, n_individuals: int = 1500, n_merchants: int = 40,
                 start: datetime = datetime(2026, 10, 1), days: int = 30):
        self.rng = random.Random(seed)
        self.start, self.end = start, start + timedelta(days=days)
        self.accounts: dict[str, Account] = {}
        self.ext: dict[str, dict] = {}
        self.ledger: list[dict] = []
        self.heap: list[Event] = []
        self.seq = 0
        self.refs: set[str] = set()
        self.cases: list[dict] = []
        self._used_acct: set[str] = set()
        self._build_population(n_individuals, n_merchants)

    # ------------------------------------------------------------------ setup
    def _new_acct_no(self, bank: str) -> str:
        while True:
            n = BANKS[bank]["code"] + "".join(self.rng.choice("0123456789") for _ in range(8))
            if n not in self._used_acct:
                self._used_acct.add(n)
                return n

    def _new_ref(self) -> str:
        while True:
            r = self.rng.choice("6789") + "".join(self.rng.choice("0123456789") for _ in range(11))
            if r not in self.refs:
                self.refs.add(r)
                return r

    def _add_account(self, kind: str, name: str | None = None, open_days_ago: float | None = None,
                     opening: float | None = None, bank: str | None = None, **kw) -> Account:
        rng = self.rng
        bank = bank or rng.choice(list(BANKS))
        first, last = rng.choice(FIRST), rng.choice(LAST)
        name = name or f"{first} {last}"
        handle = BANKS[bank]["handle"]
        vpa_base = name.lower().replace(" ", ".")[:14].strip(".")
        vpa = f"{vpa_base}{rng.randint(1, 999)}@{handle}"
        if open_days_ago is None:
            open_days_ago = rng.uniform(365, 3650)
        open_date = self.start + timedelta(days=-open_days_ago) if open_days_ago >= 0 else self.start
        if opening is None:
            opening = round(rng.lognormvariate(math.log(40000), 0.8), 2) if open_date < self.start else 0.0
        a = Account(acct=self._new_acct_no(bank), bank=bank, name=name, vpa=vpa,
                    phone="9" + "".join(rng.choice("0123456789") for _ in range(9)),
                    open_date=open_date, kind=kind, opening_balance=opening, **kw)
        a.balance = opening
        self.accounts[a.acct] = a
        return a

    def _build_population(self, n_ind: int, n_merch: int):
        rng = self.rng
        self.individuals = [self._add_account("individual") for _ in range(n_ind)]
        shop_words = ["Stores", "Traders", "Textiles", "Mobiles", "Bakery", "Medicals", "Electricals", "Agencies"]
        self.merchants = [self._add_account("merchant", name=f"{rng.choice(LAST)} {rng.choice(shop_words)}",
                                            opening=round(rng.uniform(50000, 400000), 2))
                          for _ in range(n_merch)]
        self.jeweller = self._add_account("merchant", name="Sri Kamakshi Jewellers",
                                          opening=round(rng.uniform(800000, 2000000), 2), bank="TAMR")
        self.merchants.append(self.jeweller)
        self.nodal = self._add_account("nodal", name="PayFlow Nodal Pool AC", opening=5_000_000.0, bank="KAVR")
        for nm, vpa in EXT_MERCHANTS:
            self.ext[f"EXT:MERCH:{vpa}"] = {"name": nm, "vpa": vpa, "mode": "UPI"}
        for e in EMPLOYERS:
            self.ext[f"EXT:EMPLOYER:{e}"] = {"name": e, "mode": "NEFT"}
        self.ext["EXT:SUPPLIER"] = {"name": "WHOLESALE SETTLEMENT", "mode": "NEFT"}
        self.ext["EXT:BANKCHG"] = {"name": "BANK CHARGES", "mode": "CHG"}
        for vpa, kind in SINK_VPAS.items():
            self.ext[f"SINK:{kind}:{vpa}"] = {"name": vpa.split("@")[0].split(".")[0].upper(), "vpa": vpa, "mode": "UPI"}
        for i in range(40):
            c = rng.choice(CITIES)
            atm = f"ATM-{c}-{rng.randint(1000, 9999)}"
            self.ext[f"SINK:ATM:{atm}"] = {"atm_id": atm, "city": CITY_NAMES[c], "mode": "ATM"}
        self.atms = [k for k in self.ext if k.startswith("SINK:ATM:")]
        # Friends of mules who send small camouflage credits
        for i in range(30):
            nm = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
            self.ext[f"EXT:P2P:{i}"] = {"name": nm, "vpa": f"{nm.lower().replace(' ', '.')}{i}@okpay", "mode": "UPI"}

    # ------------------------------------------------------------ scheduling
    def schedule(self, ts: datetime, kind: str, **payload):
        self.seq += 1
        heapq.heappush(self.heap, Event(ts.replace(microsecond=0), self.seq, kind, payload))

    def _rand_time(self, day: int, h0=7, h1=23) -> datetime:
        return self.start + timedelta(days=day, seconds=self.rng.uniform(h0 * 3600, h1 * 3600))

    def _plan_normal_activity(self):
        rng = self.rng
        days = (self.end - self.start).days
        ext_merch = [k for k in self.ext if k.startswith("EXT:MERCH:")]
        for a in self.individuals:
            emp = rng.choice(EMPLOYERS)
            salary = round(rng.lognormvariate(math.log(45000), 0.5), -2)
            landlord = rng.choice(self.individuals)
            rent = round(rng.uniform(6000, 25000), -2)
            for d in range(days):
                if d == 0:
                    self.schedule(self._rand_time(d, 9, 12), "pay", src=f"EXT:EMPLOYER:{emp}", dst=a.acct,
                                  amount=salary, mode="NEFT")
                if d == 4 and landlord is not a:
                    self.schedule(self._rand_time(d), "pay", src=a.acct, dst=landlord.acct, amount=rent, mode="UPI")
                for _ in range(self._poisson(1.1)):
                    amt = round(min(rng.lognormvariate(math.log(350), 0.9), 15000), 2)
                    dst = rng.choice(self.merchants).acct if rng.random() < 0.45 else rng.choice(ext_merch)
                    self.schedule(self._rand_time(d), "pay", src=a.acct, dst=dst, amount=amt, mode="UPI")
                if rng.random() < 0.15:
                    self.schedule(self._rand_time(d), "pay", src=a.acct, dst=rng.choice(self.individuals).acct,
                                  amount=round(rng.uniform(200, 5000), -1), mode="UPI")
                if rng.random() < 0.12:
                    self.schedule(self._rand_time(d), "pay", src=a.acct, dst=rng.choice(self.atms),
                                  amount=float(rng.choice([2000, 3000, 5000, 10000])), mode="ATM")
                if rng.random() < 0.03:
                    self.schedule(self._rand_time(d), "pay", src=a.acct, dst=self.nodal.acct,
                                  amount=float(rng.choice([500, 1000, 2000])), mode="UPI")
                if d == 14:
                    self.schedule(self._rand_time(d, 1, 3), "pay", src=a.acct, dst="EXT:BANKCHG",
                                  amount=17.70, mode="CHG")
        for m in self.merchants + [self.nodal]:
            for d in range(days):
                self.schedule(self.start + timedelta(days=d, hours=23, minutes=rng.randint(0, 50)),
                              "settle", acct=m.acct)

    def _poisson(self, lam: float) -> int:
        L, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= self.rng.random()
            if p < L:
                return k
            k += 1

    # ------------------------------------------------------------ mule rings
    def add_ring(self, ring_id: int, n_l1=3, n_l2=6, n_l3=4, n_coll=2, structuring=True):
        rng = self.rng
        ring = {"id": ring_id, "structuring": structuring, "L1": [], "L2": [], "L3": [], "COLLECTOR": []}
        for role, n in (("L1", n_l1), ("L2", n_l2), ("L3", n_l3), ("COLLECTOR", n_coll)):
            for _ in range(n):
                a = self._add_account("mule", open_days_ago=-rng.uniform(1, 12), opening=0.0,
                                      ring=ring_id, role=role)
                a.open_date = self.start + timedelta(days=rng.uniform(2, 14))
                a.slow = role in ("L2", "L3") and rng.random() < 0.25
                ring[role].append(a)
                # light camouflage: a few small credits/spends after opening
                for _ in range(rng.randint(1, 4)):
                    t = a.open_date + timedelta(hours=rng.uniform(1, 72))
                    self.schedule(t, "pay", src=f"EXT:P2P:{rng.randint(0, 29)}", dst=a.acct,
                                  amount=float(rng.choice([500, 1000, 1500, 2000])), mode="UPI")
        self.rings = getattr(self, "rings", {})
        self.rings[ring_id] = ring
        return ring

    def add_case(self, case_id: str, ring_id: int, day: float, total: float, tranches: int = 2):
        rng = self.rng
        ring = self.rings[ring_id]
        victim = rng.choice([a for a in self.individuals if a.kind == "individual"])
        victim.kind = "individual"
        victim.opening_balance += total * 1.2          # savings the victim was tricked into moving
        victim.balance += total * 1.2
        t = (self.start + timedelta(days=day)).replace(microsecond=0)
        parts = self._split(total, tranches)
        refs = []
        for p in parts:
            dst = rng.choice(ring["L1"])
            mode = "IMPS" if p > 100000 else "UPI"
            self.schedule(t, "pay", src=victim.acct, dst=dst.acct, amount=round(p, 2), mode=mode,
                          case_id=case_id, note="INVESTMENT")
            refs.append({"ts": t, "amount": round(p, 2), "beneficiary": dst.acct})
            t = (t + timedelta(minutes=rng.uniform(8, 60))).replace(microsecond=0)
        self.cases.append({"case_id": case_id, "ring": ring_id, "victim": victim.acct, "total": round(total, 2),
                           "tranches": refs, "complaint_ts": t + timedelta(minutes=rng.uniform(20, 150))})

    def _split(self, total: float, k: int) -> list[float]:
        w = [self.rng.uniform(0.5, 1.5) for _ in range(k)]
        s = sum(w)
        parts = [round(total * x / s, 2) for x in w]
        parts[-1] = round(total - sum(parts[:-1]), 2)
        return parts

    def _dwell(self, a: Account) -> timedelta:
        med = {"L1": 18, "L2": 30, "L3": 45, "COLLECTOR": 50}[a.role]
        mins = self.rng.lognormvariate(math.log(med), 0.6)
        if a.slow:
            mins += self.rng.uniform(6 * 60, 40 * 60)   # a mule who sits on money for hours/days
        return timedelta(minutes=max(2.0, mins))

    def _mule_received(self, a: Account, amount: float, ts: datetime):
        a.pending += amount
        if not a.scheduled:
            a.scheduled = True
            self.schedule(ts + self._dwell(a), "mule_forward", acct=a.acct)

    def _mule_forward(self, a: Account, ts: datetime):
        rng = self.rng
        a.scheduled = False
        keep = max(50.0, a.pending * rng.uniform(0.01, 0.03))      # commission stays behind
        move = min(a.pending - keep, a.balance - keep)
        a.pending = 0.0
        if move < 500:
            return
        ring = self.rings[a.ring]
        plan: list[tuple[str, float, str]] = []    # (dst, amount, mode)
        if a.role == "L1":
            targets = rng.sample(ring["L2"], k=min(len(ring["L2"]), rng.randint(2, 4)))
            for tgt, amt in zip(targets, self._split(move, len(targets))):
                plan += self._chunks(tgt.acct, amt, ring["structuring"])
        elif a.role == "L2":
            rest = move
            if rng.random() < 0.15:                                  # partial direct cash-out
                cash = min(rest * 0.2, 40000)
                plan += self._atm_chunks(cash)
                rest -= sum(x[1] for x in plan)
            if rng.random() < 0.12:                                  # loop back into another L2 (cycle)
                other = rng.choice([x for x in ring["L2"] if x is not a])
                amt = round(rest * 0.25, 2)
                plan.append((other.acct, amt, "UPI"))
                rest -= amt
            pool = ring["L3"] + ring["COLLECTOR"]
            targets = rng.sample(pool, k=rng.randint(1, 2))
            for tgt, amt in zip(targets, self._split(rest, len(targets))):
                plan += self._chunks(tgt.acct, amt, ring["structuring"])
        elif a.role == "L3":
            tgt = rng.choice(ring["COLLECTOR"])
            plan += self._chunks(tgt.acct, move, False)
        else:  # COLLECTOR: cash-out mix
            rest = move
            if rng.random() < 0.5 and rest > 60000:
                amt = round(rest * rng.uniform(0.08, 0.15), 2)
                plan.append((self.jeweller.acct, amt, "UPI" if amt <= 100000 else "IMPS"))
                rest -= amt
            if rng.random() < 0.35:
                amt = round(rest * rng.uniform(0.05, 0.12), 2)
                plan.append((self.nodal.acct, amt, "UPI" if amt <= 100000 else "IMPS"))
                rest -= amt
            cash = rest * rng.uniform(0.15, 0.3)
            plan += self._atm_chunks(cash)
            rest -= sum(x[1] for x in plan if x[0].startswith("SINK:ATM"))
            crypto = [k for k in self.ext if k.startswith("SINK:CRYPTO")]
            wallet = [k for k in self.ext if k.startswith("SINK:WALLET")]
            c_amt = round(rest * rng.uniform(0.6, 0.85), 2)
            plan += [(rng.choice(crypto), x, "UPI") for x in self._split_max(c_amt, 100000)]
            w_amt = round(rest - c_amt, 2)
            plan += [(rng.choice(wallet), x, "UPI") for x in self._split_max(w_amt, 100000)]
        t = ts
        for dst, amt, mode in plan:
            if amt <= 0:
                continue
            t += timedelta(seconds=rng.uniform(25, 240))
            self.schedule(t, "pay", src=a.acct, dst=dst, amount=round(amt, 2), mode=mode, mule=True)

    def _chunks(self, dst: str, amt: float, structuring: bool) -> list[tuple[str, float, str]]:
        if structuring and amt > 50000:
            out, rest = [], amt
            while rest > 49999:
                c = round(self.rng.uniform(45000, 49950), 2)
                out.append((dst, c, "UPI"))
                rest -= c
            if rest > 0:
                out.append((dst, round(rest, 2), "UPI"))
            return out
        return [(dst, round(x, 2), "UPI" if x <= 100000 else "IMPS") for x in self._split_max(amt, 200000)]

    def _split_max(self, amt: float, mx: float) -> list[float]:
        n = max(1, math.ceil(amt / mx))
        return self._split(amt, n) if n > 1 else [round(amt, 2)]

    def _atm_chunks(self, total: float) -> list[tuple[str, float, str]]:
        out, rest = [], total
        atm = self.rng.choice(self.atms)
        while rest >= 10000:
            amt = float(self.rng.choice([10000, 15000, 20000]))
            if amt > rest:
                amt = 10000.0
            out.append((atm, amt, "ATM"))
            rest -= amt
        return out

    # ------------------------------------------------------------ execution
    def _is_internal(self, x: str) -> bool:
        return x in self.accounts

    def _pay(self, ts: datetime, src: str, dst: str, amount: float, mode: str, **kw):
        if amount <= 0:
            return
        s = self.accounts.get(src)
        d = self.accounts.get(dst)
        if s is not None:
            if s.open_date > ts or s.balance < amount:
                if kw.get("mule") and s.balance > 100:   # mules send what they have
                    amount = round(s.balance - 50, 2)
                else:
                    return
            s.balance = round(s.balance - amount, 2)
        if d is not None:
            if d.open_date > ts:
                if s is not None:
                    s.balance = round(s.balance + amount, 2)
                return
            d.balance = round(d.balance + amount, 2)
        ref = self._new_ref() if mode in ("UPI", "IMPS", "NEFT") else ""
        rec = {"txn_id": f"T{len(self.ledger):07d}", "ts": ts, "src": src, "dst": dst, "amount": round(amount, 2),
               "mode": mode, "ref": ref, "case_id": kw.get("case_id") or "", "note": kw.get("note") or ""}
        self.ledger.append(rec)
        if kw.get("case_id"):
            for c in self.cases:
                if c["case_id"] == kw["case_id"]:
                    for tr in c["tranches"]:
                        if tr["ts"] == ts and tr["beneficiary"] == dst and "ref" not in tr:
                            tr["ref"], tr["txn_id"] = ref, rec["txn_id"]
                            break
        if d is not None and d.kind == "mule":
            self._mule_received(d, amount, ts)

    def _settle(self, ts: datetime, acct: str):
        a = self.accounts[acct]
        if a.kind == "nodal":
            amt = round(a.balance - 5_000_000.0 * self.rng.uniform(0.9, 1.0), 2)
        else:
            amt = round(a.balance * self.rng.uniform(0.6, 0.85) - a.opening_balance * 0.3, 2)
        if amt > 1000:
            self._pay(ts, acct, "EXT:SUPPLIER", amt, "NEFT")

    def run(self):
        self._plan_normal_activity()
        while self.heap:
            ev = heapq.heappop(self.heap)
            if ev.ts >= self.end:
                continue
            if ev.kind == "pay":
                self._pay(ev.ts, **ev.payload)
            elif ev.kind == "mule_forward":
                self._mule_forward(self.accounts[ev.payload["acct"]], ev.ts)
            elif ev.kind == "settle":
                self._settle(ev.ts, ev.payload["acct"])
        return self

    # ------------------------------------------------------------ export
    def _cp_info(self, cp: str) -> dict:
        if cp in self.accounts:
            a = self.accounts[cp]
            return {"cp_name": a.name, "cp_vpa": a.vpa, "cp_acct": a.acct, "cp_bank": a.bank}
        e = self.ext[cp]
        return {"cp_name": e.get("name"), "cp_vpa": e.get("vpa"), "cp_acct": None, "cp_bank": None,
                "atm_id": e.get("atm_id"), "city": e.get("city")}

    def export_statement(self, acct: str, path: Path):
        a = self.accounts[acct]
        rows = [r for r in self.ledger if r["src"] == acct or r["dst"] == acct]
        period_start = max(self.start, a.open_date)
        bal = a.opening_balance
        out = []
        for r in rows:
            d = "D" if r["src"] == acct else "C"
            cp = r["dst"] if d == "D" else r["src"]
            info = self._cp_info(cp)
            mode = r["mode"]
            if mode == "IMPS" and not info.get("cp_acct"):
                mode = "UPI"
            if mode == "UPI" and not info.get("cp_vpa"):
                info["cp_vpa"] = f"{info['cp_acct']}@{BANKS[info['cp_bank']]['handle']}"
            t = {"direction": d, "mode": mode, "ref": r["ref"], "note": r["note"], **info}
            bal = round(bal - r["amount"] if d == "D" else bal + r["amount"], 2)
            narr = narration(a.bank, t)
            out.append(write_row(a.bank, r["ts"], narr, r["ref"], r["amount"] if d == "D" else 0.0,
                                 r["amount"] if d == "C" else 0.0, bal))
        meta = [["Account Number", a.acct], ["Account Holder", a.name.upper()],
                ["Account Open Date", a.open_date.strftime("%d/%m/%Y")],
                ["Statement Period", f"{period_start:%d/%m/%Y} to {self.end - timedelta(days=1):%d/%m/%Y}"],
                ["Opening Balance", f"{a.opening_balance:.2f}"]]
        title = f"{BANKS[a.bank]['name']} - Statement of Account"
        path.parent.mkdir(parents=True, exist_ok=True)
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            write_xlsx(path, title, meta, COLUMNS[a.bank], out, a.bank)
        elif suffix == ".pdf":
            write_pdf(path, title, meta, COLUMNS[a.bank], out)
        else:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow([title])
                w.writerows(meta)
                w.writerow([])
                w.writerow(COLUMNS[a.bank])
                w.writerows(out)
        return path

    def write_ground_truth(self, out: Path):
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "ledger.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(self.ledger[0].keys()))
            w.writeheader()
            for r in self.ledger:
                w.writerow({**r, "ts": r["ts"].isoformat()})
        with open(out / "accounts.csv", "w", newline="", encoding="utf-8") as f:
            cols = ["acct", "bank", "name", "vpa", "phone", "open_date", "kind", "ring", "role",
                    "opening_balance", "is_mule"]
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for a in self.accounts.values():
                w.writerow({"acct": a.acct, "bank": a.bank, "name": a.name, "vpa": a.vpa, "phone": a.phone,
                            "open_date": a.open_date.date().isoformat(), "kind": a.kind, "ring": a.ring or "",
                            "role": a.role or "", "opening_balance": a.opening_balance,
                            "is_mule": int(a.kind == "mule")})
        with open(out / "cases.json", "w", encoding="utf-8") as f:
            json.dump(self.cases, f, default=str, indent=2)


def statement_format(w: "World", a: Account) -> str:
    """Kaveri Bank sends PDFs, Tamira Bank sends Excel, the rest CSV. Very long statements
    (nodal/pool accounts) come as CSV e-statements from every bank."""
    n = sum(1 for r in w.ledger if r["src"] == a.acct or r["dst"] == a.acct)
    if n > 400:
        return "csv"
    return {"KAVR": "pdf", "TAMR": "xlsx"}.get(a.bank, "csv")


def write_xlsx(path: Path, title: str, meta: list, columns: list, rows: list, bank: str):
    """Excel statement with native number and date cells, like a real bank download."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Statement"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=13)
    for m in meta:
        ws.append(m)
    ws.append([])
    ws.append(columns)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    money_cols = {i for i, c in enumerate(columns) if c in ("Debit", "Credit", "Running Balance")}
    date_col = columns.index("Posting Date") if "Posting Date" in columns else None
    for r in rows:
        cells = []
        for i, v in enumerate(r):
            if i in money_cols:
                cells.append(float(v) if v not in ("", None) else None)
            elif i == date_col:
                cells.append(datetime.strptime(v, "%d-%b-%Y"))
            else:
                cells.append(v)
        ws.append(cells)
        if date_col is not None:
            ws.cell(row=ws.max_row, column=date_col + 1).number_format = "DD-MMM-YYYY"
    for col, width in zip("ABCDEF", (14, 10, 70, 14, 14, 16)):
        ws.column_dimensions[col].width = width
    wb.save(path)


def write_pdf(path: Path, title: str, meta: list, columns: list, rows: list):
    """PDF statement: header block plus a ruled transaction table repeated across pages."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    ss = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(path), pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=10 * mm, bottomMargin=10 * mm, title=title)
    el = [Paragraph(title, ss["Heading2"])]
    for k, v in meta:
        el.append(Paragraph(f"{k}: {v}", ss["BodyText"]))
    el.append(Spacer(1, 4 * mm))
    widths = [34 * mm, 20 * mm, 118 * mm, 26 * mm, 24 * mm, 24 * mm, 28 * mm]
    t = Table([columns] + rows, colWidths=widths[: len(columns)], repeatRows=1)
    t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), "Helvetica"), ("FONTSIZE", (0, 0), (-1, -1), 6.5),
                           ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                           ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8"))]))
    el.append(t)
    doc.build(el)


def build_default_world(seed: int = 7, out_dir: str | Path = "data") -> World:
    """Two rings, five cases. Ring 1 handles 3 complaints (multi-victim)."""
    out = Path(out_dir)
    w = World(seed=seed)
    w.add_ring(1, structuring=True)
    w.add_ring(2, n_l1=2, n_l2=4, n_l3=2, n_coll=1, structuring=False)
    w.add_case("CASE-01", 1, day=19.45, total=480000, tranches=3)
    w.add_case("CASE-02", 1, day=19.52, total=225000, tranches=2)
    w.add_case("CASE-03", 1, day=20.40, total=640000, tranches=3)
    w.add_case("CASE-04", 2, day=21.30, total=310000, tranches=2)
    w.add_case("CASE-05", 2, day=23.60, total=150000, tranches=1)
    w.run()
    w.write_ground_truth(out / "ground_truth")

    r1, r2 = w.rings[1], w.rings[2]
    victims1 = [c["victim"] for c in w.cases if c["ring"] == 1]
    victims2 = [c["victim"] for c in w.cases if c["ring"] == 2]
    batches = {
        # What police typically have first: victims + the first two layers.
        "ring1_batch1": victims1 + [a.acct for a in r1["L1"] + r1["L2"]],
        # Second request round (what the next-request recommender should point to).
        "ring1_batch2": [a.acct for a in r1["L3"] + r1["COLLECTOR"]] + [w.jeweller.acct, w.nodal.acct],
        "ring2_all": victims2 + [a.acct for k in ("L1", "L2", "L3", "COLLECTOR") for a in r2[k]],
    }
    for b, accts in batches.items():
        for acct in dict.fromkeys(accts):
            a = w.accounts[acct]
            w.export_statement(acct, out / "statements" / b / f"{a.bank}_{acct}.{statement_format(w, a)}")
    # Complaints as a complainant would report them (from the victim's own statement / SMS).
    cdir = out / "complaints"
    cdir.mkdir(parents=True, exist_ok=True)
    for c in w.cases:
        with open(cdir / f"{c['case_id']}.json", "w", encoding="utf-8") as f:
            json.dump({"case_id": c["case_id"], "ack_no": "3310" + c["case_id"][-2:].zfill(2) + c["victim"][-8:],
                       "victim_account": c["victim"],
                       "complaint_ts": c["complaint_ts"].isoformat(timespec="seconds"),
                       "fraud_transactions": [{"ref": tr.get("ref"), "amount": tr["amount"],
                                               "ts": tr["ts"].isoformat(timespec="seconds")}
                                              for tr in c["tranches"]]}, f, indent=2)
    return w


if __name__ == "__main__":
    import sys
    w = build_default_world(out_dir=sys.argv[1] if len(sys.argv) > 1 else "data")
    print(f"{len(w.accounts)} accounts, {len(w.ledger)} transactions, {len(w.cases)} cases")
