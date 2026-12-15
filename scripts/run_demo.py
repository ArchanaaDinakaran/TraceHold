"""Command-line demo: run both investigation rounds on the synthetic data and write output/.

    python scripts/run_demo.py            # uses data/ (generates it first if missing)
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracehold.pipeline import case_meta, load_case, plan_case  # noqa: E402
from tracehold.report import write_all  # noqa: E402


def main():
    data, out = ROOT / "data", ROOT / "output"
    if not (data / "statements" / "ring1_batch1").exists():
        from tracehold.generator import build_default_world
        build_default_world(out_dir=data)
    metrics = json.loads((data / "eval.json").read_text(encoding="utf-8")) if (data / "eval.json").exists() else None
    audit = out / "audit_log.jsonl"
    audit.unlink(missing_ok=True)

    # Round 1: the golden hour. Only the victims' and first layers' statements have arrived.
    comps1 = [data / "complaints" / f"CASE-0{i}.json" for i in (1, 2)]
    case = load_case([data / "statements" / "ring1_batch1"], comps1, audit)
    first = min(datetime.fromisoformat(json.loads(c.read_text(encoding="utf-8"))["complaint_ts"]) for c in comps1)
    plan = plan_case(case, as_of=first + timedelta(minutes=30))
    write_all(plan, case.det, case.stmts, case.audit, out / "round1_golden_hour", case_meta(case), metrics)
    print("Round 1 (golden hour):", {k: plan.summary[k] for k in ("holdable_now", "accounts_to_lien", "next_requests")})

    # Round 2: the requested statements have arrived; the full trail.
    comps2 = comps1 + [data / "complaints" / "CASE-03.json"]
    case = load_case([data / "statements" / "ring1_batch1", data / "statements" / "ring1_batch2"], comps2, audit)
    plan = plan_case(case, as_of=None)
    write_all(plan, case.det, case.stmts, case.audit, out / "round2_full_trail", case_meta(case), metrics)
    print("Round 2 (full trail):  ", {k: plan.summary[k] for k in ("holdable_now", "accounts_to_lien", "next_requests")})
    ok, n = case.audit.verify()
    print(f"Audit log: {n} entries, chain {'INTACT' if ok else 'BROKEN'}. Outputs in {out}")


if __name__ == "__main__":
    main()
