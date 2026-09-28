#!/usr/bin/env python3
"""Is a per-application budget able to reproduce per-edge arming?

    python3 check_budget_model.py task_ledger_baseline.json

The generator caps each application at `runtime` cycles of arming and applies
that one number to every edge of the app. The static table instead arms each
edge for its own window. If those disagree, no per-app budget can match the
static injected volume, and the cap has to move to per-edge granularity.
"""
import json
import sys


def main() -> int:
    apps = json.load(open(sys.argv[1]))["apps"]

    static_vol = runtime_vol = 0.0
    mismatched = 0
    rows = []
    for app in apps:
        runtime = int(app["runtime"])
        edges = app["edges"]
        if not edges:
            continue
        lengths = [int(e["window_off"]) - int(e["window_on"]) for e in edges]
        pirs = [float(e["pir"]) for e in edges]

        s = sum(p * L for p, L in zip(pirs, lengths))
        r = sum(p * runtime for p in pirs)
        static_vol += s
        runtime_vol += r

        # the per-app budget that WOULD reproduce this app's static volume
        exact = s / sum(pirs) if sum(pirs) else 0
        if min(lengths) != max(lengths) or lengths[0] != runtime:
            mismatched += 1
        rows.append((int(app["id"]), runtime, len(edges),
                     min(lengths), max(lengths), exact))

    print(f"{'app':>4} {'runtime':>8} {'edges':>6} {'win_min':>8} "
          f"{'win_max':>8} {'exact_budget':>13}")
    for app_id, rt, n, lo, hi, exact in rows:
        flag = "" if lo == hi == rt else "  <-- differs"
        print(f"{app_id:>4} {rt:>8} {n:>6} {lo:>8} {hi:>8} {exact:>13.1f}{flag}")

    print()
    print(f"apps whose edge windows != runtime : {mismatched} / {len(rows)}")
    print(f"static injectable packets          : {static_vol:,.1f}")
    print(f"per-app runtime budget would give  : {runtime_vol:,.1f}")
    if static_vol:
        print(f"model error                        : "
              f"{(runtime_vol - static_vol) / static_vol * 100:+.1f}%")
    print()
    if mismatched:
        print("Edge windows differ from app runtime, so a single per-app budget")
        print("cannot match static injection. Cap arming per edge instead.")
        return 1
    print("Per-app budget is exact for this workload.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
