"""Robustness check: rebuild the Candolim replica with 5 random seeds, add 70+ legitimate accounts as decoys,
and count false alarms and wrongly protected mules."""
import sys, shutil, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from scenarios.candolim import build
from tracehold.generator import statement_format
from tracehold.pipeline import load_case
rows=[]
for seed in (26, 7, 101, 555, 2026):
    d=Path(__file__).resolve().parents[1]/'data'/f'cdl_seed_{seed}'; shutil.rmtree(d, ignore_errors=True)
    w=build(d, seed=seed)
    # decoys: legit businesses + busy individuals whose statements police would also see
    dec=[a for a in w.merchants]+sorted(w.individuals, key=lambda a: -a.opening_balance)[:30]+[w.nodal]
    for a in dec:
        w.export_statement(a.acct, d/'statements'/'decoys'/f'{a.bank}_{a.acct}.{statement_format(w,a)}')
    gt=pd.read_csv(d/'ground_truth/accounts.csv',dtype={'acct':str}); mules=set(gt[gt.is_mule==1].acct)
    shell={a.acct for a in w.accounts.values() if getattr(a,'shell',False)}
    c=load_case([d/'statements'/x for x in ('batch1','batch2','decoys')], sorted((d/'complaints').glob('*.json')), d/'a.jsonl')
    det=c.det[~c.det.account.isin(c.victims)]
    hi=set(det[det.risk=='HIGH'].account); med=set(det[det.risk=='MEDIUM'].account)
    legit=set(det.account)-mules
    rows.append(dict(seed=seed, seeds=f"{len(c.seeds)}/{sum(len(x['tranches']) for x in w.cases)}",
        analysed=len(det), mules=len(set(det.account)&mules), legit=len(legit),
        high_mule=len(hi&mules), high_legit=len(hi&legit), med_legit=len(med&legit),
        recall_high=round(len(hi&mules)/len(set(det.account)&mules),3),
        shell_protected=len(set(det[det.business_guard].account)&shell),
        shell_high=len(shell&hi), shell_med=len(shell&med),
        legit_protected=len(set(det[det.business_guard].account)&legit)))
print(pd.DataFrame(rows).to_string(index=False))
