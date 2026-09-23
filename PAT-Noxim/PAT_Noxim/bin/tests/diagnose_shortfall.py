#!/usr/bin/env python3
"""Explain the gap between our per-flow measurement and Noxim's global total.

Candidate causes, which make DIFFERENT predictions:

  (A) IN-FLIGHT TAIL. A flow stops being reported once its application is
      dropped; packets already traversing the network keep arriving and are
      never captured. Predicts: gap is small, roughly pir*latency per dropped
      flow, and flows reach close to their expected volume before being cut.

  (B) COMPLETION THRESHOLD. Flows are declared delivered at --done-fraction
      (default 0.9) of expected and then stop injecting. Predicts: dropped
      flows cluster at ~0.9 of expected, and the DYNAMIC RUN GENUINELY MOVES
      LESS DATA than the static one - a fidelity issue, not just a
      measurement one.

  (C) END-OF-RUN TAIL. Traffic delivered after the final snapshot (between
      the last epoch boundary and the end of simulation) is counted by Noxim
      but appears in no state file. Predicts: gap concentrated in flows still
      active at the end.

  (D) WRONG SAMPLING - a real bug. Predicts: long-lived flows reporting
      implausibly little regardless of how long they ran.

    python3 diagnose_shortfall.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import STATE_RE, default_bin_dir, load_json, numbered  # noqa: E402

TOTAL_FLITS = re.compile(r"Total received flits\s*:\s*([\d.eE+-]+)")
TOTAL_PACKETS = re.compile(r"Total received packets\s*:\s*([\d.eE+-]+)")


def bucket(ratios, edges=(0.0, 0.5, 0.8, 0.85, 0.9, 0.95, 1.0, 1.5, 9e9)):
    out = []
    for lo, hi in zip(edges, edges[1:]):
        n = sum(1 for r in ratios if lo <= r < hi)
        if n:
            out.append((lo, hi, n))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--ledger", type=Path, default=None)
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    log = args.log or (bd / "epoch_run.log")
    ledger_path = args.ledger or (bd / "task_ledger.json")
    states = numbered(str(bd / "epoch_traffic" / "runtime_state_epoch_*.json"), STATE_RE)
    if not states:
        print(f"no runtime_state files under {bd}")
        return 1

    hw_f: dict[tuple[int, int], int] = {}
    hw_p: dict[tuple[int, int], int] = {}
    last: dict[tuple[int, int], int] = {}
    first: dict[tuple[int, int], int] = {}
    for n, p in states:
        for f in load_json(p)["flows"]:
            k = (f["src"], f["dst"])
            hw_f[k] = max(hw_f.get(k, 0), int(f["received_flits"]))
            hw_p[k] = max(hw_p.get(k, 0), int(f["received_packets"]))
            first.setdefault(k, n)
            last[k] = n

    final_epoch = states[-1][0]
    survivors = {k for k in hw_f if last[k] == final_epoch}
    dropped = {k for k in hw_f if last[k] < final_epoch}

    print("=" * 70)
    print("SHORTFALL DIAGNOSIS")
    print("=" * 70)
    print(f"flows observed            : {len(hw_f)}")
    print(f"  dropped before the end  : {len(dropped)}")
    print(f"  still active at the end : {len(survivors)}")

    gap_p = gap_f = None
    if log.is_file():
        text = log.read_text(errors="replace")
        mf, mp = TOTAL_FLITS.search(text), TOTAL_PACKETS.search(text)
        if mf and mp:
            nf, np_ = float(mf.group(1)), float(mp.group(1))
            gap_f = nf - sum(hw_f.values())
            gap_p = np_ - sum(hw_p.values())
            print(f"\nunattributed flits        : {gap_f:.0f} "
                  f"({gap_f/nf:.1%} of Noxim's total)")
            print(f"unattributed packets      : {gap_p:.0f} "
                  f"({gap_p/np_:.1%} of Noxim's total)")

    # ---- the decisive measurement: did flows reach their expected volume? --
    if ledger_path.is_file():
        led = load_json(ledger_path)
        expected = {}
        for a in led.get("apps", []):
            for e in a["edges"]:
                key = (e["src_node"], e["dst_node"])
                expected[key] = expected.get(key, 0.0) + float(e["expected_packets"])

        common = [k for k in hw_p if expected.get(k, 0) > 0]
        print(f"\nflows with a known target in the CURRENT ledger: {len(common)}")
        print("(note: the ledger is rewritten each epoch, so finished apps are")
        print(" absent from it - this covers surviving flows only)")
        if common:
            ratios = [hw_p[k] / expected[k] for k in common]
            print(f"\n  achieved / expected packets:")
            print(f"    median {statistics.median(ratios):.2f}   "
                  f"mean {statistics.mean(ratios):.2f}   "
                  f"min {min(ratios):.2f}   max {max(ratios):.2f}")
            print("    distribution:")
            for lo, hi, n in bucket(ratios):
                bar = "#" * min(40, n * 40 // max(1, len(ratios)))
                print(f"      {lo:4.2f}-{hi:<5.2f} {n:5d}  {bar}")
            near90 = sum(1 for r in ratios if 0.88 <= r <= 0.94)
            print(f"\n    flows sitting in the 0.88-0.94 band: {near90} "
                  f"({near90/len(ratios):.0%})")
            print("    A pile-up here is the signature of cause (B): flows cut off")
            print("    the moment they crossed the --done-fraction threshold.")

    # ---- cause (C): traffic after the last snapshot -----------------------
    if states:
        last_cycle = load_json(states[-1][1])["cycle"]
        print(f"\nlast snapshot at cycle    : {last_cycle}")
        print("  Any traffic delivered after this point is counted by Noxim but")
        print("  appears in no state file (cause C). Compare against -sim.")

    # ---- cause (D): implausible long-lived flows --------------------------
    suspects = [(k, last[k] - first[k] + 1) for k in hw_f
                if (last[k] - first[k] + 1) >= 3 and hw_p[k] == 0]
    print(f"\nlong-lived flows delivering nothing: {len(suspects)}")
    if suspects:
        for k, e in sorted(suspects, key=lambda x: -x[1])[:10]:
            print(f"    {k}: alive {e} epochs, 0 packets")
        print("  Cross-check against the pir=0 zero-volume rows from stage 1")
        print("  before treating these as cause (D).")
    else:
        print("  none - inconsistent with cause (D) (wrong-router sampling).")

    print(f"\nsurvivor flows with zero packets: "
          f"{len([k for k in survivors if hw_p[k] == 0])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
