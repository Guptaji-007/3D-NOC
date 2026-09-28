#!/usr/bin/env python3
"""Does the static baseline schedule fit inside the simulated window?

    python3 check_horizon.py traffic_baseline.txt task_ledger_baseline.json <sim_cycles>

If the mapper's last window closes after the simulation ends, the static run
never reaches its later applications. Comparing delivered volume against a
dynamic run that arms everything immediately then measures how much of the
schedule fit in the window - not how good either schedule is.
"""
import json
import sys


def main() -> int:
    traffic, ledger_path, sim = sys.argv[1], sys.argv[2], int(sys.argv[3])

    rows = []
    for line in open(traffic):
        line = line.strip()
        if line and not line.startswith("%"):
            f = line.split()
            rows.append((float(f[2]), int(f[4]), int(f[5])))

    horizon = max(off for _, _, off in rows)
    fires = sum(1 for _, on, _ in rows if on < sim)
    armed_in = sum(min(off, sim) - on for _, on, off in rows if on < sim)
    armed_all = sum(off - on for _, on, off in rows)

    # packets the table would inject if every row were fully armed
    want_in = sum(pir * max(0, min(off, sim) - on) for pir, on, off in rows)
    want_all = sum(pir * (off - on) for pir, on, off in rows)

    print(f"rows                      : {len(rows)}")
    print(f"schedule horizon (cycles) : {horizon}")
    print(f"simulated                 : {sim}")
    print(f"rows starting before sim  : {fires} / {len(rows)}")
    print(f"armed cycles in window    : {armed_in:,} / {armed_all:,} "
          f"({armed_in / armed_all * 100:.1f}%)")
    print(f"injectable packets        : {want_in:,.0f} / {want_all:,.0f} "
          f"({want_in / want_all * 100:.1f}%)")

    apps = json.load(open(ledger_path)).get("apps", [])
    late = [a["id"] for a in apps
            if all(e["window_on"] >= sim for e in a["edges"]) and a["edges"]]
    print(f"applications              : {len(apps)}")
    print(f"never started in static   : {len(late)}")

    print()
    if horizon > sim:
        print(f"TRUNCATED: the schedule needs {horizon} cycles but only {sim} were")
        print(f"simulated. The static run could inject at most "
              f"{want_in / want_all * 100:.1f}% of the")
        print("workload, so a volume comparison against the dynamic run is not")
        print(f"meaningful. Re-run both with -sim >= {horizon}.")
        return 1
    print("OK: the whole static schedule fits inside the simulated window.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
