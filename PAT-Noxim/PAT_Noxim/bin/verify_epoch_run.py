#!/usr/bin/env python3
"""Check the correctness invariants of a dynamic epoch run.

Run from the noxim bin directory after an epoch-mode simulation:

    python3 verify_epoch_run.py [--dir epoch_traffic] [--ledger task_ledger.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

STATE_RE = re.compile(r"runtime_state_epoch_(\d+)\.json$")
TRAFFIC_RE = re.compile(r"traffic_epoch_(\d+)\.txt$")


def numbered(paths, pattern):
    out = []
    for path in paths:
        match = pattern.search(path.name)
        if match:
            out.append((int(match.group(1)), path))
    return [p for _, p in sorted(out)]


def read_traffic(path: Path):
    """Returns (rows, periodic_rows).

    A row with a 7th field sets t_period, and Noxim evaluates rows as
    `cycle % t_period` inside (t_on, t_off) - so an explicit t_period makes
    the row fire again every period for the rest of the run instead of once.
    That silently multiplies injected traffic, so it is reported.
    """
    rows, periodic = [], 0
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("%"):
            continue
        f = line.split()
        rows.append((int(f[0]), int(f[1]), float(f[2]), float(f[3]),
                     int(f[4]), int(f[5])))
        if len(f) >= 7 and int(f[6]) > 0:
            periodic += 1
    return rows, periodic


def worst_cumulative_pir(rows):
    """Largest total injection rate any one source carries at any cycle.

    Noxim thresholds one uniform draw against the SUM of a source's active
    outgoing rates. Above 1.0 that source injects every cycle and its later
    flows become unreachable, delivering nothing. Individually valid rates
    can still sum past 1.0, which is why the per-row range check is not
    enough on its own.
    """
    by_src = {}
    for src, _, pir, _, on, off in rows:
        by_src.setdefault(src, []).extend([(on, pir), (off, -pir)])
    worst_src, worst = -1, 0.0
    for src, events in by_src.items():
        events.sort()
        running = 0.0
        for _, delta in events:
            running += delta
            if running > worst:
                worst_src, worst = src, running
    return worst_src, worst


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=Path("epoch_traffic"))
    ap.add_argument("--ledger", type=Path, default=Path("task_ledger.json"))
    args = ap.parse_args()

    ledger = json.loads(args.ledger.read_text())
    total_nodes = ledger["mesh"]["total_nodes"]
    app_of_flow = {}
    for app in ledger["apps"]:
        for e in app["edges"]:
            app_of_flow.setdefault((e["src_node"], e["dst_node"]), set()).add(app["id"])

    states = numbered(args.dir.glob("runtime_state_epoch_*.json"), STATE_RE)
    traffics = numbered(args.dir.glob("traffic_epoch_*.txt"), TRAFFIC_RE)
    # epoch number -> the cycle that epoch's table was generated at
    boundary_of = {}
    for path in states:
        m = STATE_RE.search(path.name)
        try:
            boundary_of[int(m.group(1))] = json.loads(path.read_text())["cycle"]
        except (ValueError, KeyError):
            pass
    if not states:
        print(f"FAIL: no state files in {args.dir}")
        return 1

    errs = []

    # --- states: observed delivery is monotonic per flow -------------------
    prev = {}
    for path in states:
        d = json.loads(path.read_text())
        if "flows" not in d:
            errs.append(f"{path.name}: no 'flows' (stale pre-Phase-2 binary)")
            continue
        for f in d["flows"]:
            k = (f["src"], f["dst"])
            if k in prev and f["received_packets"] < prev[k]:
                errs.append(f"{path.name}: {k} packets went "
                            f"{prev[k]} -> {f['received_packets']}")
            prev[k] = f["received_packets"]

    # --- traffic files: shrinking, future-windowed, valid ------------------
    # Per-epoch ownership and completion, when the generator recorded them.
    # With these, "a finished app came back" is checked exactly; without them
    # the fallback below infers ownership from the final ledger, which is
    # stale for earlier epochs and misfires on just-in-time placement (an app
    # that has not started yet legitimately leaves the table and returns).
    ledger_of = {int(p.stem.split("_")[-1]): p
                 for p in args.dir.glob("ledger_epoch_*.json")}
    done_at = {}
    for rp in args.dir.glob("resume_epoch_*.txt"):
        done = set()
        for line in rp.read_text().splitlines():
            f = line.split()
            if len(f) >= 3 and f[0] == "S" and f[2] == "done":
                done.add(int(f[1]))
        done_at[int(rp.stem.split("_")[-1])] = done
    exact = bool(ledger_of) and bool(done_at)
    done_so_far: set[int] = set()

    seen_apps_prev = None
    dropped_apps: set[int] = set()
    for path in traffics:
        epoch_no = int(TRAFFIC_RE.search(path.name).group(1))
        boundary = boundary_of.get(epoch_no)
        rows, periodic = read_traffic(path)
        if not rows:
            errs.append(f"{path.name}: empty traffic file")
            continue
        if periodic:
            errs.append(f"{path.name}: {periodic} rows carry an explicit "
                        "t_period and will re-fire every period, inflating "
                        "injected traffic (emit 6 fields, not 7)")

        apps_here = set()
        for i, (s, d, pir, por, on, off) in enumerate(rows):
            if not 0 <= s < total_nodes or not 0 <= d < total_nodes:
                errs.append(f"{path.name} row {i}: node out of [0,{total_nodes})")
            if not 0.0 <= pir <= 1.0 or not 0.0 <= por <= 1.0:
                errs.append(f"{path.name} row {i}: pir/por outside [0,1]")
            if not on < off:
                errs.append(f"{path.name} row {i}: window_on >= window_off")
            # Tables overlap by design - each carries the remaining schedule
            # from its own boundary, preserving the mapper's stagger. What
            # must never happen is a row armed for an already-simulated cycle.
            if boundary is not None and on < boundary:
                errs.append(f"{path.name} row {i}: window {on} starts before "
                            f"the epoch boundary {boundary}")
            apps_here |= app_of_flow.get((s, d), set())

        worst_src, worst = worst_cumulative_pir(rows)
        if worst > 1.0:
            errs.append(f"{path.name}: source {worst_src} carries a cumulative "
                        f"injection rate of {worst:.3f}; above 1.0 it injects "
                        "every cycle and its later flows can never be selected")

        # completed applications must never come back, in ANY later epoch
        if exact and epoch_no in ledger_of:
            apps_here = {int(a["id"]) for a in
                         json.loads(ledger_of[epoch_no].read_text())["apps"]}
            done_so_far |= done_at.get(epoch_no, set())
            revived = apps_here & done_so_far
            if revived:
                errs.append(f"{path.name}: finished apps {sorted(revived)} "
                            "scheduled again")
        else:
            revived = apps_here & dropped_apps
            if revived:
                errs.append(f"{path.name}: apps {sorted(revived)} reappeared "
                            "after being dropped")
            if seen_apps_prev is not None:
                dropped_apps |= seen_apps_prev - apps_here
            seen_apps_prev = apps_here

        print(f"{path.name}: {len(rows):5d} rows, window [{rows[0][4]}, {rows[0][5]}), "
              f"{len(apps_here)} apps active")

    if errs:
        print("\nFAIL")
        for e in errs:
            print("  -", e)
        return 1

    print(f"\nOK: {len(states)} states, {len(traffics)} traffic files; "
          "delivery monotonic, no completed app revived, windows advance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
