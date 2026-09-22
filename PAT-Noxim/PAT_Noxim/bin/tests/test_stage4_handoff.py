#!/usr/bin/env python3
"""STAGE 4 - the generator -> mapper handoff, and pinning across epochs.

The resume_epoch_NNN.txt files are the only channel through which runtime
knowledge reaches the mapper. Two properties matter most and are checkable
from these files alone, without re-running anything:

  * a finished application is never handed back as unfinished, and
  * a running application is handed back on EXACTLY the cores it already
    occupies (relocating live work would drop in-flight packets).

    python3 test_stage4_handoff.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (Checker, RESUME_RE, default_bin_dir,  # noqa: E402
                    load_json, numbered, read_resume)

VALID = {"done", "running", "pending"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    epoch_dir = bd / "epoch_traffic"

    c = Checker("STAGE 4", "Generator -> mapper handoff: completion & pinning")
    resumes = numbered(str(epoch_dir / "resume_epoch_*.txt"), RESUME_RE)
    if not resumes:
        c.skip(f"no resume_epoch_*.txt in {epoch_dir} "
               "(only produced when -traffic_epoch_mapper is used)")
        return c.report()

    parsed = []
    parse_errs = []
    for n, p in resumes:
        try:
            parsed.append((n, p, *read_resume(p)))
        except ValueError as e:
            parse_errs.append(str(e))
    c.check("S4.1", "every resume file parses (well-formed S/P lines)",
            not parse_errs, "\n".join(parse_errs[:5]))
    if parse_errs:
        return c.report()

    # --- field validity ---------------------------------------------------
    bad_status, bad_rem, bad_node = [], [], []
    ledger_path = bd / "task_ledger.json"
    total_nodes = None
    if ledger_path.is_file():
        total_nodes = load_json(ledger_path).get("mesh", {}).get("total_nodes")

    for n, p, status, placement in parsed:
        for app, s in status.items():
            if s["status"] not in VALID:
                bad_status.append(f"{p.name}: app {app} status {s['status']!r}")
            if s["remaining"] < 0:
                bad_rem.append(f"{p.name}: app {app} remaining={s['remaining']}")
        if total_nodes:
            for app, tasks in placement.items():
                for t, node in tasks.items():
                    if not 0 <= node < total_nodes:
                        bad_node.append(f"{p.name}: app {app} task {t} node {node}")

    c.check("S4.2", f"every status is one of {sorted(VALID)}",
            not bad_status, "\n".join(bad_status[:5]))
    c.check("S4.3", "no negative remaining injection budget",
            not bad_rem, "\n".join(bad_rem[:5]))
    c.check("S4.4", "all handed-back placements are valid mesh nodes",
            not bad_node, "\n".join(bad_node[:5]))

    # --- placements only for running apps --------------------------------
    stray = []
    for n, p, status, placement in parsed:
        for app in placement:
            st = status.get(app, {}).get("status")
            if st != "running":
                stray.append(f"{p.name}: app {app} has placements but status={st}")
    c.check("S4.5", "placements are handed back only for running applications",
            not stray, "\n".join(stray[:5]))

    # --- done applications get zero budget --------------------------------
    budgeted_done = []
    for n, p, status, _ in parsed:
        for app, s in status.items():
            if s["status"] == "done" and s["remaining"] > 0:
                budgeted_done.append(f"{p.name}: app {app} done but remaining={s['remaining']}")
    c.check("S4.6", "a finished application is never given injection budget",
            not budgeted_done, "\n".join(budgeted_done[:5]))

    # --- THE completion invariant, visible directly in the handoff --------
    ever_done: set[int] = set()
    revived = []
    for n, p, status, _ in parsed:
        for app, s in status.items():
            if app in ever_done and s["status"] != "done":
                revived.append(f"{p.name}: app {app} was done, now {s['status']!r}")
        ever_done |= {a for a, s in status.items() if s["status"] == "done"}
    c.check("S4.7", "once an application is reported done it is never un-done",
            not revived, "\n".join(revived[:5]))

    # --- THE pinning invariant -------------------------------------------
    # A running app handed back in two consecutive resume files must be on the
    # same cores both times.
    moved = []
    last_place: dict[int, dict[int, int]] = {}
    for n, p, status, placement in parsed:
        for app, tasks in placement.items():
            if app in last_place and last_place[app] != tasks:
                before, after = last_place[app], tasks
                diffs = [f"task {t}: {before.get(t)} -> {after.get(t)}"
                         for t in set(before) | set(after) if before.get(t) != after.get(t)]
                moved.append(f"{p.name}: running app {app} relocated ({'; '.join(diffs[:3])})")
            last_place[app] = tasks
    c.check("S4.8", "a running application is never relocated between epochs",
            not moved, "\n".join(moved[:5]))

    # --- budget never exceeds what the epoch can hold ---------------------
    done_counts = [sum(1 for s in st.values() if s["status"] == "done")
                   for _, _, st, _ in parsed]
    c.check("S4.9", "the count of finished applications never decreases",
            all(b >= a for a, b in zip(done_counts, done_counts[1:])),
            f"done counts: {done_counts[:12]}")

    first_status = parsed[0][2]
    print(f"\n  summary: {len(parsed)} handoffs, "
          f"{len(first_status)} applications tracked, "
          f"{len(ever_done)} reached done, "
          f"{len(last_place)} had pinned placements")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
