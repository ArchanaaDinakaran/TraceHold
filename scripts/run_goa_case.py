"""Run the Goa / Candolim replica from the committed example data and score it against the answer key.

    python scripts/run_goa_case.py

This uses exactly the files a user would upload in the app (examples/goa_candolim/statements and /complaints),
so what it prints is what the app shows. The answer key is only used to score the result.
Writes a PDF case report, notices and CSVs to output/goa_candolim/.
"""
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracehold.pipeline import case_meta, load_case, plan_case  # noqa: E402
from tracehold.report import write_all  # noqa: E402

GOA = ROOT / "examples" / "goa_candolim"
OUT = ROOT / "output" / "goa_candolim"
R1, R2, DEC = (GOA / "statements" / d for d in ("round1_first_requests", "round2_follow_up", "decoys_legitimate"))
COMPLAINTS = sorted((GOA / "complaints").glob("*.json"))
OUT.mkdir(parents=True, exist_ok=True)

acc = pd.read_csv(GOA / "answer_key" / "accounts.csv", dtype={"acct": str, "phone": str})
mules, vpa = set(acc[acc.is_mule == 1].acct), dict(zip(acc.acct, acc.vpa))
round2 = {p.stem.split("_")[1] for p in R2.glob("*")}
decoys = {p.stem.split("_")[1] for p in DEC.glob("*")}
complaints = [json.loads(p.read_text(encoding="utf-8")) for p in COMPLAINTS]
loss = sum(f["amount"] for c in complaints for f in c["fraud_transactions"])
first = min(datetime.fromisoformat(c["complaint_ts"]) for c in complaints)
print(f"Goa replica: {len(complaints)} complaints, {sum(len(c['fraud_transactions']) for c in complaints)} fraud payments, "
      f"victim loss Rs {loss:,.0f}, {len(mules)} mule accounts in the answer key\n")

# --- Round 1: what police have first (victims + layers 1-2)
t = time.time()
c1 = load_case([R1], COMPLAINTS, OUT / "audit_round1.jsonl")
p1 = plan_case(c1, as_of=first + timedelta(minutes=30))
gh_requests = len(p1.next_requests)
nr = plan_case(c1, as_of=None).next_requests         # once all round-1 statements are read
ids = set(nr.identifier) if len(nr) else set()
asked = {a for a in round2 if a in ids or vpa.get(a) in ids}
print(f"Round 1  ({len(c1.stmts)} statements, {len(c1.txns):,} rows, {time.time()-t:.0f}s)")
print(f"  golden hour (first complaint + 30 min): {p1.summary['accounts_to_lien']} liens, holdable "
      f"Rs {p1.summary['holdable_now']:,.0f}, conservation gap Rs {p1.summary['conservation_gap']}")
print(f"  next statements to request: {gh_requests} at the golden hour; {len(nr)} once all round-1 statements are read "
      f"-> covers {len(asked)}/{len(round2)} of the real round-2 accounts")
write_all(p1, c1.det, c1.stmts, c1.audit, OUT / "round1_golden_hour", case_meta(c1), None)

# --- Round 2 (+ decoys): everything police would eventually hold
t = time.time()
c2 = load_case([R1, R2, DEC], COMPLAINTS, OUT / "audit_round2.jsonl")
p2 = plan_case(c2, as_of=None)
det = c2.det[~c2.det.account.isin(c2.victims)]
high = set(det[(det.risk == "HIGH") & ~det.business_guard].account)
here = set(det.account) & mules
d_ = det[det.account.isin(decoys)]
reported = sum(len(c["fraud_transactions"]) for c in complaints)
print(f"\nRound 2 + legitimate decoys  ({len(c2.stmts)} statements, {len(c2.txns):,} rows, {time.time()-t:.0f}s)")
print(f"  fraud payments matched to statements : {len(c2.seeds)}/{reported}")
print(f"  statements that reconcile            : {sum(s.recon['passed'] for s in c2.stmts.values())}/{len(c2.stmts)}")
print(f"  HIGH-risk precision / recall         : {len(high & mules)/max(1, len(high)):.1%} / {len(high & mules)/len(here):.1%}"
      f"  ({len(high)} flagged, {len(here)} real mules)")
print(f"  mules wrongly protected as business  : {len(set(det[det.business_guard].account) & mules)}")
print(f"  decoys flagged HIGH / MEDIUM / protected: {int((d_.risk=='HIGH').sum())} / {int((d_.risk=='MEDIUM').sum())} / "
      f"{int(d_.business_guard.sum())}  (of {len(d_)})")
print(f"  full-trail plan: {p2.summary['accounts_to_lien']} liens, cut of {len(p2.cut['accounts'])} accounts, "
      f"conservation gap Rs {p2.summary['conservation_gap']}")
write_all(p2, c2.det, c2.stmts, c2.audit, OUT / "round2_full_trail", case_meta(c2), None)
ok, n = c2.audit.verify()
print(f"  audit log: {n} entries, chain {'intact' if ok else 'BROKEN'}")
print(f"\nReports written to {OUT}")
