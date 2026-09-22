#!/usr/bin/env python3
"""Verify Noxim's per-epoch runtime state files.

Checks, for every epoch boundary that occurred:
  1. the set of flows Noxim reported matches the traffic table that was
     actually loaded at that moment,
  2. a flow's measured delivery never decreases from one epoch to the next,
  3. counts are non-negative and delivery is happening at all.

Which table is "actually loaded" matters: Noxim runs epoch 0 on the initial
table, and only then writes runtime_state_epoch_001.json. So state N reflects
the table loaded *before* epoch N-1, and when generation fails for an epoch no
new file is written and the previous table simply stays in force.
"""
import glob
import json
import re
import sys
from pathlib import Path

STATE_RE = re.compile(r"runtime_state_epoch_(\d+)\.json$")
TRAFFIC_RE = re.compile(r"traffic_epoch_(\d+)\.txt$")

EPOCH_DIR = Path("epoch_traffic")
INITIAL = Path("traffic_pair.txt")


def read_pairs(path):
    pairs = set()
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("%"):
            continue
        f = line.split()
        pairs.add((int(f[0]), int(f[1])))
    return pairs


def main():
    if not INITIAL.is_file():
        print(f"FAIL: {INITIAL} not found (run from the noxim bin directory)")
        return 1

    states = []
    for p in glob.glob(str(EPOCH_DIR / "runtime_state_epoch_*.json")):
        m = STATE_RE.search(p)
        if m:
            states.append((int(m.group(1)), Path(p)))
    states.sort()
    if not states:
        print("FAIL: no runtime_state files")
        return 1

    # traffic_epoch_N.txt becomes the active table for state N+1 onward, until
    # a later one replaces it. Build that timeline once.
    tables = {}
    for p in glob.glob(str(EPOCH_DIR / "traffic_epoch_*.txt")):
        m = TRAFFIC_RE.search(p)
        if m:
            tables[int(m.group(1))] = Path(p)

    def active_table(state_n):
        """The table loaded when epoch (state_n - 1) ran."""
        candidates = [n for n in tables if n < state_n]
        return tables[max(candidates)] if candidates else INITIAL

    errs = []
    prev = {}
    reload_points = []

    for n, path in states:
        d = json.loads(path.read_text())
        if "flows" not in d:
            print(f"FAIL: {path.name} has keys {list(d)} - no 'flows'.")
            print("      Written by a pre-Phase-2 noxim binary; wipe epoch_traffic/ and re-run.")
            return 1

        flows = d["flows"]
        table = active_table(n)
        expected = read_pairs(table)
        got = {(f["src"], f["dst"]) for f in flows}

        if got != expected:
            errs.append(
                f"{path.name}: flow set != {table.name} "
                f"({len(expected - got)} missing, {len(got - expected)} extra)")

        for f in flows:
            k = (f["src"], f["dst"])
            if k in prev and f["received_flits"] < prev[k]:
                errs.append(f"{path.name}: {k} received_flits regressed "
                            f"{prev[k]} -> {f['received_flits']}")
            if f["received_flits"] < 0 or f["received_packets"] < 0:
                errs.append(f"{path.name}: {k} negative counts")
            prev[k] = max(prev.get(k, 0), f["received_flits"])

        if not reload_points or reload_points[-1][1] != table.name:
            reload_points.append((n, table.name))

        delivered = sum(f["received_flits"] for f in flows)
        print(f"{path.name}: cycle={d['cycle']:>6} flows={len(flows):>4} "
              f"delivered={delivered:>7} flits   (table: {table.name})")

    total_final = sum(f["received_flits"]
                      for f in json.loads(states[-1][1].read_text())["flows"])
    if total_final == 0:
        errs.append("last epoch shows 0 flits delivered - traffic not flowing?")

    print("\ntable timeline (epoch at which each table became active):")
    for n, name in reload_points:
        print(f"  state {n:>3} onward: {name}")

    if errs:
        print("\nFAIL")
        for e in errs[:25]:
            print("  -", e)
        if len(errs) > 25:
            print(f"  ... and {len(errs) - 25} more")
        return 1

    print(f"\nOK: {len(states)} states checked against {len(reload_points)} "
          "distinct tables; flow sets match, delivery monotonic, delivery > 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
