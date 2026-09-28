#!/usr/bin/env python3
"""Predict dynamic-vs-static injected volume from the baseline ledger alone.

    python3 check_double_arm.py task_ledger_baseline.json <epoch_cycles> <sim_cycles>

The initial traffic table is live from cycle 0 until the first epoch boundary.
If the generator's arming ledger starts empty at that boundary, every
application is then granted a fresh full-runtime budget on top of whatever the
initial table already injected. This computes the resulting inflation, so it
can be compared against the measured volume gap before changing any code.
"""
import json
import sys


def main() -> int:
    ledger_path, epoch, sim = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    apps = json.load(open(ledger_path))["apps"]

    static_vol = dynamic_vol = 0.0
    double_cycles = 0
    for app in apps:
        runtime = int(app["runtime"])
        for e in app["edges"]:
            pir = float(e["pir"])
            on, off = int(e["window_on"]), int(e["window_off"])

            # static: the mapper's own window, clipped to the simulated span
            static_vol += pir * max(0, min(off, sim) - on)

            # dynamic: whatever the initial table injected before the first
            # boundary, plus a full fresh runtime budget afterwards
            already = max(0, min(off, epoch) - on)
            dynamic_vol += pir * (already + runtime)
            double_cycles += already

    print(f"applications                 : {len(apps)}")
    print(f"first epoch boundary         : cycle {epoch}")
    print(f"uncredited arming (cycles)   : {double_cycles:,}")
    print(f"static injectable packets    : {static_vol:,.0f}")
    print(f"dynamic injectable packets   : {dynamic_vol:,.0f}")
    if static_vol:
        print(f"predicted inflation          : "
              f"{(dynamic_vol - static_vol) / static_vol * 100:+.1f}%")
    print()
    print("Compare 'predicted inflation' against the measured gap in the")
    print("VALIDITY GATE. If they agree, the uncredited first-epoch arming is")
    print("the cause; if not, something else is inflating the dynamic run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
