#!/usr/bin/env python3
"""STEP 6 - more applications placed live by re-mapping more often.

    python3 verify/verify_step6_live.py <jit run, long epoch> <jit run, short epoch>

An application can only be placed with live measurements if it starts after
the first re-mapping. Applications that start at cycle 0 are always placed by
the static plan (nothing has been measured yet), but those that start a little
later are caught by a shorter epoch.

  V1 the shorter epoch never places fewer applications live (correctness),
     and places more of them (effect, when the long epoch misses some)
  V2 both runs still inject exactly the static volume and complete
  V3 no application is placed twice in the shorter-epoch run
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import Checker, arming_log, durable, epoch_dir, summary  # noqa


def live(run: Path) -> tuple[set[int], Counter]:
    placed = Counter()
    for rec in arming_log(epoch_dir(run)):
        placed.update(rec.get("placed", []))
    return set(placed), placed


def main() -> int:
    long_run, short_run = Path(sys.argv[1]), Path(sys.argv[2])
    c = Checker("STEP 6: live placement vs epoch length")
    a, _ = live(long_run)
    b, counts = live(short_run)
    total = len(summary(short_run).get("runtime", {})) or "?"
    c.info(f"applications placed live: long epoch {len(a)}, short epoch {len(b)} "
           f"(of {total})")
    c.check("V1 the shorter epoch never places fewer applications live",
            len(b) >= len(a), f"{len(a)} -> {len(b)}")
    late = sum(1 for o in durable(epoch_dir(long_run)).get("origin", {}).values() if o > 0)
    if len(a) >= late:
        c.info(f"V1 'more' NOT EXERCISED: the long epoch already places all {late} "
               "late-starting applications live")
    else:
        c.effect("V1 the shorter epoch places more applications live",
                 len(b) > len(a), f"{len(a)} -> {len(b)}")
    for label, run in (("long", long_run), ("short", short_run)):
        s = summary(run)
        c.check(f"V2 {label} epoch: volume {s.get('volume_error_pct', 0):+.2f}%, "
                f"{s.get('outcome')}, {s.get('failures')} failures",
                abs(s.get("volume_error_pct", 99)) <= 0.5
                and s.get("outcome") == "workload_complete" and s.get("failures") == 0)
    twice = [k for k, v in counts.items() if v > 1]
    c.check("V3 no application placed twice in the short-epoch run", not twice,
            f"{twice}")
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
