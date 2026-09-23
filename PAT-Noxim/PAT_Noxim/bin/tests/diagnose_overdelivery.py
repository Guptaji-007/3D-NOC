#!/usr/bin/env python3
"""Why did some flows deliver far more than pir * runtime?

The injection budget is supposed to cap every application at `runtime` cycles
of arming across the whole run. If flows exceed their expected volume, either
the budget is not being enforced, or the emitted window is wider than the
budget granted. This pins down which.

    python3 diagnose_overdelivery.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (RESUME_RE, STATE_RE, TRAFFIC_RE, default_bin_dir,  # noqa: E402
                    load_json, numbered, read_resume, read_traffic)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    args = ap.parse_args()
    bd = args.bin_dir.resolve()
    ed = bd / "epoch_traffic"

    led = load_json(bd / "task_ledger.json")
    apps = {int(a["id"]): a for a in led.get("apps", [])}
    state = load_json(ed / "completed_apps.json") if (ed / "completed_apps.json").is_file() else {}
    armed = {int(k): int(v) for k, v in state.get("armed", {}).items()}
    done = {int(x) for x in state.get("done", [])}

    print("=" * 74)
    print("A) The applications still unfinished at the end")
    print("=" * 74)
    print(f"{'app':>5} {'runtime':>9} {'armed':>9} {'armed/runtime':>14}  status")
    for i, a in sorted(apps.items()):
        rt = int(a["runtime"])
        am = armed.get(i, 0)
        ratio = am / rt if rt else float("inf")
        flag = ""
        if am >= rt:
            flag = "  <-- budget EXHAUSTED yet still scheduled!"
        elif ratio > 1.0:
            flag = "  <-- over budget"
        print(f"{i:>5} {rt:>9} {am:>9} {ratio:>13.2f}x{flag}")
    print(f"\ndone set: {len(done)} apps;  armed entries: {len(armed)}")

    # ---- B) total emitted window per app vs its runtime -------------------
    print()
    print("=" * 74)
    print("B) Total window actually emitted per app, summed over every table")
    print("=" * 74)
    print("   The budget caps ARMING. What matters physically is the sum of")
    print("   emitted window lengths - if that exceeds runtime, the app injected")
    print("   more than the workload specifies.")

    tables = numbered(str(ed / "traffic_epoch_*.txt"), TRAFFIC_RE)
    # map each flow to an owning app using the final ledger where possible
    owner = {}
    for i, a in apps.items():
        for e in a["edges"]:
            owner[(e["src_node"], e["dst_node"])] = i

    emitted: dict[int, int] = {}
    unowned_rows = 0
    for _, p, in [(n, p) for n, p in tables]:
        for r in read_traffic(p):
            k = (r["src"], r["dst"])
            if k in owner:
                emitted[owner[k]] = emitted.get(owner[k], 0) + (r["off"] - r["on"])
            else:
                unowned_rows += 1

    print(f"\n{'app':>5} {'runtime':>9} {'emitted window':>16} {'ratio':>8}")
    for i in sorted(emitted):
        rt = int(apps[i]["runtime"])
        em = emitted[i]
        print(f"{i:>5} {rt:>9} {em:>16} {em/rt if rt else 0:>7.2f}x"
              + ("   <-- OVER" if em > rt * 1.05 else ""))
    print(f"\nrows whose flow is not owned by a final-ledger app: {unowned_rows}")
    print("(expected: rows from applications that finished earlier)")

    # ---- C) budget granted in the handoffs, per app -----------------------
    print()
    print("=" * 74)
    print("C) Budget handed to the mapper each epoch (S-line 5th field)")
    print("=" * 74)
    resumes = numbered(str(ed / "resume_epoch_*.txt"), RESUME_RE)
    granted: dict[int, int] = {}
    zero_budget_active = 0
    for n, p in resumes:
        st, _ = read_resume(p)
        for i, s in st.items():
            if s["status"] != "done":
                granted[i] = granted.get(i, 0) + s["remaining"]
                if s["remaining"] == 0:
                    zero_budget_active += 1
    print(f"non-done apps handed a ZERO budget: {zero_budget_active} occurrences")
    print("  (the mapper substitutes a FULL epoch window when budget is 0,")
    print("   so these inject without being budget-tracked)")
    print(f"\n{'app':>5} {'runtime':>9} {'granted total':>15} {'ratio':>8}")
    for i in sorted(granted):
        rt = int(apps[i]["runtime"]) if i in apps else 0
        g = granted[i]
        r = g / rt if rt else 0
        print(f"{i:>5} {rt:>9} {g:>15} {r:>7.2f}x" + ("   <-- OVER" if rt and g > rt * 1.05 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
