"""Stress-test TraceHold on the Candolim replica and score it against ground truth."""
import json
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scenarios.candolim import build  # noqa: E402
from tracehold.pipeline import load_case, plan_case  # noqa: E402

data = ROOT / "data" / "candolim"
shutil.rmtree(data, ignore_errors=True)
t0 = time.time()
w = build(data)
gt_acc = pd.read_csv(data / "ground_truth" / "accounts.csv", dtype={"acct": str})
mule_set = set(gt_acc[gt_acc.is_mule == 1].acct)
shell = {a.acct for a in w.accounts.values() if getattr(a, "shell", False)}
loss = sum(c["total"] for c in w.cases)
print(f"World: {len(w.accounts)} accounts, {len(w.ledger)} txns, {len(w.cases)} complaints, "
      f"victim loss Rs {loss:,.0f}, {len(mule_set)} mule accounts ({len(shell)} shell current accts)  [{time.time()-t0:.1f}s]")

C = sorted((data / "complaints").glob("*.json"))
cj = [json.loads(p.read_text(encoding="utf-8")) for p in C]
R = {}
for label, dirs in (("Round 1 (victims + L1 + L2)", ["batch1"]), ("Round 2 (+ L3 + collectors)", ["batch1", "batch2"])):
    t1 = time.time()
    case = load_case([data / "statements" / d for d in dirs], C, data / f"audit_{len(dirs)}.jsonl")
    t_load = time.time() - t1
    det = case.det[~case.det.account.isin(case.victims)]
    hi = set(det[(det.risk == "HIGH") & ~det.business_guard].account)
    guarded_mules = set(det[det.business_guard].account) & mule_set
    analysed_mules = set(det.account) & mule_set
    tp = len(hi & mule_set)
    seeds_found = len(case.seeds)
    seeds_total = sum(len(c["fraud_transactions"]) for c in cj)
    # (a) the consolidated case as police actually get it: after the last complaint
    last = max(datetime.fromisoformat(c["complaint_ts"]) for c in cj)
    t2 = time.time()
    p_late = plan_case(case, as_of=last + timedelta(minutes=30))
    t_plan = time.time() - t2
    # (b) if each complaint had been acted on 30 min after it was filed (golden-hour discipline)
    gh = []
    for c in cj:
        first = min(datetime.fromisoformat(f["ts"]) for f in c["fraud_transactions"])
        hrs = (datetime.fromisoformat(c["complaint_ts"]) + timedelta(minutes=30) - first).total_seconds() / 3600
        cur = p_late.curve[p_late.curve.case_id == c["case_id"]]
        share = float(cur.loc[(cur.hours_after_first_fraud - hrs).abs().idxmin(), "recoverable_share"] or 0) if len(cur) else 0.0
        amt = sum(f["amount"] for f in c["fraud_transactions"])
        gh.append({"case": c["case_id"], "type": c["fraud_type"], "loss": amt, "reported_after_h": round(hrs, 1),
                   "share_at_report": share, "recoverable": amt * share,
                   "share_at_10min": float(cur.iloc[1]["recoverable_share"] or 0) if len(cur) > 1 else 0.0})
    gh = pd.DataFrame(gh)
    sm = p_late.summary
    R[label] = dict(
        statements=len(case.stmts), txns=len(case.txns), load_s=round(t_load, 1), plan_s=round(t_plan, 1),
        seeds=f"{seeds_found}/{seeds_total}",
        high=len(hi), precision=round(tp / len(hi), 3) if hi else 0, recall=round(tp / len(analysed_mules), 3),
        mules_wrongly_protected=len(guarded_mules), shell_wrongly_protected=len(guarded_mules & shell),
        conservation_gap=sm.get("conservation_gap"), holdable_late=sm["holdable_now"], liens=sm["accounts_to_lien"],
        next_requests=sm["next_requests"], cut=len(p_late.cut.get("accounts", [])),
        gh_recoverable=round(gh.recoverable.sum()), gh=gh)

for k, r in R.items():
    print(f"\n== {k}")
    for kk, v in r.items():
        if kk != "gh":
            print(f"  {kk:26s} {v}")
gh = R["Round 2 (+ L3 + collectors)"]["gh"]
print("\nGolden-hour recovery by fraud type (round 2 data):")
print(gh.groupby("type").agg(cases=("case", "count"), loss=("loss", "sum"), median_report_h=("reported_after_h", "median"),
                             recoverable=("recoverable", "sum"), at_10min=("share_at_10min", "mean")).assign(share=lambda d: (d.recoverable / d.loss).round(3)))
print(f"\nTotal loss Rs {loss:,.0f} | recoverable if each complaint acted on in 30 min: Rs {gh.recoverable.sum():,.0f} "
      f"({gh.recoverable.sum()/loss:.1%}) | real case froze ~13% (Rs 120 cr of Rs 900 cr)")
