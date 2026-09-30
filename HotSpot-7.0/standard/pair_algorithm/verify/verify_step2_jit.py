#!/usr/bin/env python3
"""STEP 2 - just-in-time placement.

    python3 verify/verify_step2_jit.py <jit_run> --nojit <step1_run>

Both runs must be the same workload through epoch_harness.py, the first with
--env MAPPER_JIT=1. Checks that no application is placed before the epoch its
turn arrives, that waiting applications cost nothing, and that every one of
them still runs to completion; then compares the two runs.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import (Checker, arming_log, durable, epoch_dir,  # noqa
                     read_resume, resumes, summary)


def placement_counts(log: list[dict]) -> Counter:
    counts = Counter()
    for rec in log:
        counts.update(rec.get("placed", []))
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--nojit", type=Path, required=True)
    args = ap.parse_args()

    d = epoch_dir(args.run)
    c = Checker("STEP 2: just-in-time placement")
    log = arming_log(d)
    res = {n: read_resume(p) for n, p in resumes(d).items()}
    state = durable(d)
    if not log or not res:
        c.check("run has step-1 instrumentation", False, str(d))
        return c.done()
    origin = {int(k): v for k, v in state.get("origin", {}).items()}

    waited = sum(len(r.get("waiting", [])) for r in log)
    if waited == 0:
        # Not a failure: in this workload every application starts before the
        # first epoch ends (graph.xml starts all of them at cycle 0), so JIT
        # never has anything to defer. Checking J1-J7 here would pass
        # vacuously, so say so and stop instead.
        c.info("NOT APPLICABLE: no application ever waited for its turn - every "
               "application in this")
        c.info("workload starts before the first epoch ends, so just-in-time "
               "placement never acts.")
        c.info("Steps 2-4 need a workload with staggered starts, e.g. graph3.xml.")
        return 3
    c.check(f"J0 JIT is active: some applications waited ({waited} waits)", True)

    early, late_wait = [], []
    for rec in log:
        end = rec["end"]
        for a in rec.get("placed", []):
            if origin.get(a, -1) >= end:
                early.append(f"epoch {rec['epoch']}: app {a} placed, starts at "
                             f"{origin[a]} >= epoch end {end}")
        for a in rec.get("waiting", []):
            if origin.get(a, -1) < end:
                late_wait.append(f"epoch {rec['epoch']}: app {a} kept waiting "
                                 f"though it starts at {origin.get(a)} < {end}")
    c.check("J1 no application is placed before the epoch its turn arrives",
            not early, "\n".join(early))
    c.check("J2 no application is kept waiting once its turn has arrived",
            not late_wait, "\n".join(late_wait))

    charged_wait = [f"epoch {r['epoch']}: app {a} charged {r['charged'][str(a)]}"
                    for r in log for a in r.get("waiting", [])
                    if r.get("charged", {}).get(str(a), 0) > 0]
    c.check("J3 waiting applications are charged nothing",
            not charged_wait, "\n".join(charged_wait))

    ever_waited = {a for r in log for a in r.get("waiting", [])}
    ever_live = {a for r in log for a in r.get("live", [])}
    done = set(state.get("done", []))
    lost = sorted(a for a in ever_waited if a not in ever_live and a not in done)
    c.check(f"J4 every waiting application is eventually placed "
            f"({len(ever_waited)} waited)", not lost, f"never placed: {lost}")

    s, ns = summary(args.run), summary(args.nojit)
    if s:
        c.check(f"J5 injected volume matches static ({s['volume_error_pct']:+.2f}%)",
                abs(s["volume_error_pct"]) <= 0.5)
        c.check(f"J6 workload runs to completion ({s['outcome']})",
                s["outcome"] == "workload_complete")

    # ---- comparison with step 1 (no JIT) --------------------------------
    nlog = arming_log(epoch_dir(args.nojit))
    jit_pl, nojit_pl = placement_counts(log), placement_counts(nlog)
    moved_jit = sum(1 for v in jit_pl.values() if v > 1)
    moved_nojit = sum(1 for v in nojit_pl.values() if v > 1)
    c.info("")
    c.info(f"{'':34}{'no JIT':>10}{'JIT':>10}")
    c.info(f"{'placement decisions':34}{sum(nojit_pl.values()):>10}{sum(jit_pl.values()):>10}")
    c.info(f"{'apps placed more than once':34}{moved_nojit:>10}{moved_jit:>10}")
    c.info(f"{'deferrals (no free region)':34}"
           f"{sum(len(r.get('deferred', [])) for r in nlog):>10}"
           f"{sum(len(r.get('deferred', [])) for r in log):>10}")
    if s and ns:
        for key, label in (("epochs", "epochs"), ("peak_offered_load", "peak offered load"),
                           ("active_cycles", "active cycles"),
                           ("volume_error_pct", "volume error %")):
            c.info(f"{label:34}{ns[key]:>10.4g}{s[key]:>10.4g}")
    c.check("J7 JIT re-places no more applications than no-JIT does",
            moved_jit <= moved_nojit,
            f"JIT moved {moved_jit} apps, no-JIT moved {moved_nojit}")
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
