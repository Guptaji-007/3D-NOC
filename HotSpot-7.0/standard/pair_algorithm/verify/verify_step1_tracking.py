#!/usr/bin/env python3
"""STEP 1 - no application ever disappears, and only live work is charged.

    python3 verify/verify_step1_tracking.py <run> [--prev <prev_run>]

<run> is an epoch_harness.py output dir, or a Noxim bin dir's epoch_traffic/.
It must have been produced by the step-1 generator (arming_log.jsonl,
ledger_epoch_*.json). --prev is the same workload run with the previous
algorithm (frozen mapper + frozen generator); tables are compared epoch by
epoch and every difference must be explained by a deferral the old code
mishandled.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import (Checker, arming_log, durable, epoch_dir, ledgers,  # noqa
                     read_resume, resumes, summary, tables)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--prev", type=Path)
    args = ap.parse_args()

    d = epoch_dir(args.run)
    c = Checker("STEP 1: application tracking")
    log = arming_log(d)
    state = durable(d)
    res = {n: read_resume(p) for n, p in resumes(d).items()}
    if not log or not state or not res:
        c.check("run has step-1 instrumentation (arming_log, completed_apps, "
                "resume files)", False, f"looked in {d}")
        return c.done()

    runtime = {int(k): v for k, v in state.get("runtime", {}).items()}
    armed = {int(k): v for k, v in state.get("armed", {}).items()}
    first = res[min(res)]

    # T1.1 the registry knows every application of the workload
    c.check(f"T1.1 registry holds every application ({len(runtime)} apps)",
            set(first["S"]) <= set(runtime) and len(runtime) > 0,
            f"in first resume but not registry: {sorted(set(first['S']) - set(runtime))}")

    # T1.2 every unfinished app has an S line in every epoch - never vanishes
    vanished = []
    done_so_far: set[int] = set()
    for n, r in res.items():
        done_so_far |= {a for a, s in r["S"].items() if s["status"] == "done"}
        missing = set(runtime) - set(r["S"]) - done_so_far
        if missing:
            vanished.append(f"epoch {n}: no S line for {sorted(missing)[:8]}")
    c.check("T1.2 no unfinished application ever disappears from the handoff",
            not vanished, "\n".join(vanished))

    # T1.3 charged only for live applications
    bad = []
    for rec in log:
        live = set(rec.get("live", []))
        if not live and rec.get("outcome") != "generated":
            continue
        charged = {int(k) for k, v in rec.get("charged", {}).items() if v > 0}
        if rec.get("outcome") == "generated" and "live" in rec and charged - live:
            bad.append(f"epoch {rec['epoch']}: charged but not live "
                       f"{sorted(charged - live)[:8]}")
    c.check("T1.3 budget charged only for applications with rows in the table",
            not bad, "\n".join(bad))

    # T1.4 deferred / waiting applications are charged nothing that epoch
    bad = []
    for rec in log:
        idle = set(rec.get("deferred", [])) | set(rec.get("waiting", []))
        for a in idle:
            if rec.get("charged", {}).get(str(a), 0) > 0:
                bad.append(f"epoch {rec['epoch']}: app {a} not placed but charged")
    c.check("T1.4 an application left unplaced is not charged",
            not bad, "\n".join(bad))

    # T1.5 nobody armed past its runtime
    over = [f"app {a}: armed {armed[a]} > runtime {runtime[a]}"
            for a in armed if a in runtime and armed[a] > runtime[a]]
    c.check("T1.5 no application armed longer than its runtime",
            not over, "\n".join(over))

    # T1.6 no generation failures
    failed = [r for r in log if r.get("outcome") == "kept_previous"]
    c.check("T1.6 every epoch generated a table (no failures)",
            not failed, "\n".join(f"epoch {r['epoch']}: {r.get('reason')}"
                                  for r in failed))

    s = summary(args.run)
    if s:
        # T1.7 ideal-network volume equals the static table's volume
        err = s.get("volume_error_pct", 0.0)
        c.check(f"T1.7 injected volume matches static "
                f"({s['injected_volume']:.1f} vs {s['static_volume']:.1f}, "
                f"{err:+.2f}%)", abs(err) <= 0.5)
        c.check(f"T1.8 workload runs to completion ({s['outcome']} after "
                f"{s['epochs']} epochs)", s["outcome"] == "workload_complete")

    deferrals = sum(len(r.get("deferred", [])) for r in log)
    placements = sum(len(r.get("placed", [])) for r in log)
    c.info(f"placements {placements}, deferrals {deferrals} across {len(log)} epochs")

    # ---- comparison with the previous algorithm -------------------------
    if args.prev:
        pd = epoch_dir(args.prev)
        mine, theirs = tables(d), tables(pd)
        common = sorted(set(mine) & set(theirs))
        differ = [n for n in common if not filecmp.cmp(mine[n], theirs[n],
                                                       shallow=False)]
        deferred_at = {r["epoch"] for r in log if r.get("deferred")}
        # the old code first goes wrong one epoch AFTER a deferral
        explained = [n for n in differ
                     if any(k < n for k in deferred_at)]
        c.info(f"vs previous algorithm: {len(common)} epochs compared, "
               f"{len(differ)} tables differ, {len(set(mine) ^ set(theirs))} "
               "epochs present in only one run")
        c.check("C1.1 every table that differs from the previous algorithm "
                "follows a deferral the old code mishandled",
                set(differ) <= set(explained),
                f"unexplained differences at epochs "
                f"{sorted(set(differ) - set(explained))[:10]}")
        ps = summary(args.prev)
        if s and ps:
            c.info(f"previous: volume {ps['injected_volume']:.1f} "
                   f"({ps['volume_error_pct']:+.2f}%), {ps['epochs']} epochs, "
                   f"{ps['failures']} failures, outcome {ps['outcome']}")
            c.info(f"step 1  : volume {s['injected_volume']:.1f} "
                   f"({s['volume_error_pct']:+.2f}%), {s['epochs']} epochs, "
                   f"{s['failures']} failures, outcome {s['outcome']}")
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
