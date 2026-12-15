"""Rebuild examples/goa_candolim from the scenario generator (scenarios/candolim.py), reproducibly.

    python scripts/build_goa_example.py            # seed 26, the committed data

Layout written:
  statements/round1_first_requests  victims + first two mule layers (what police request first)
  statements/round2_follow_up       layer 3 + collector accounts (what TraceHold should ask for next)
  statements/decoys_legitimate      shops, the payment pool and the busiest ordinary customers
  complaints/                       one NCRP-style complaint per victim
  answer_key/                       ground truth: accounts, every transaction, every case
"""
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scenarios.candolim import build  # noqa: E402
from tracehold.generator import statement_format  # noqa: E402

DEST = ROOT / "examples" / "goa_candolim"
N_BUSY_INDIVIDUALS = 11      # ordinary people with heavy account use: the hardest legitimate look-alikes


def main(seed: int = 26) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        w = build(tmp, seed=seed)
        victims = {c["victim"] for c in w.cases}
        use = Counter(a for r in w.ledger for a in (r["src"], r["dst"]))
        busy = sorted((a for a in w.individuals if a.acct not in victims and a.kind == "individual"),
                      key=lambda a: -use[a.acct])[:N_BUSY_INDIVIDUALS]
        for a in list(w.merchants) + [w.nodal] + busy:
            w.export_statement(a.acct, tmp / "statements" / "decoys" / f"{a.bank}_{a.acct}.{statement_format(w, a)}")
        for sub in ("statements", "complaints", "answer_key"):
            shutil.rmtree(DEST / sub, ignore_errors=True)
        for src, dst in (("statements/batch1", "statements/round1_first_requests"),
                         ("statements/batch2", "statements/round2_follow_up"),
                         ("statements/decoys", "statements/decoys_legitimate"),
                         ("complaints", "complaints"), ("ground_truth", "answer_key")):
            shutil.copytree(tmp / src, DEST / dst)
    n = {p.name: len(list(p.iterdir())) for p in (DEST / "statements").iterdir()}
    print(f"rebuilt {DEST} (seed {seed}): {n}, complaints {len(list((DEST / 'complaints').iterdir()))}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 26)
