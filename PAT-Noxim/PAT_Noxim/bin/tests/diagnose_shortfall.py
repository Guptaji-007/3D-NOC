#!/usr/bin/env python3
"""Explain the gap between our per-flow measurement and Noxim's global total.

Two very different causes produce a shortfall, and they must be told apart:

  (A) IN-FLIGHT TAIL - benign. A flow is only reported while it is in the
      active table. When it is dropped, packets already traversing the network
      keep arriving, and those late arrivals appear in no later snapshot. This
      undercounts, but only for flows that were dropped, and only by roughly
      one network-latency worth of traffic.

  (B) WRONG SAMPLING - a real bug. If getReceivedPacketsFromSource() read the
      wrong router or source, affected flows would show implausible counts
      (often zero) regardless of how long they were scheduled.

(A) predicts: flows still present in the final snapshot are measured exactly;
the deficit lives entirely in dropped flows. (B) predicts: some flows are
scheduled for many epochs yet report little or nothing.

    python3 diagnose_shortfall.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import STATE_RE, default_bin_dir, load_json, numbered  # noqa: E402

TOTAL_FLITS = re.compile(r"Total received flits\s*:\s*([\d.eE+-]+)")
TOTAL_PACKETS = re.compile(r"Total received packets\s*:\s*([\d.eE+-]+)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    ap.add_argument("--log", type=Path, default=None)
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    log = args.log or (bd / "epoch_run.log")
    states = numbered(str(bd / "epoch_traffic" / "runtime_state_epoch_*.json"), STATE_RE)
    if not states:
        print(f"no runtime_state files under {bd}")
        return 1

    # Per flow: high-water counts, first and last epoch it was reported in.
    hw_f: dict[tuple[int, int], int] = {}
    hw_p: dict[tuple[int, int], int] = {}
    first: dict[tuple[int, int], int] = {}
    last: dict[tuple[int, int], int] = {}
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

    print(f"flows observed              : {len(hw_f)}")
    print(f"  still present at the end  : {len(survivors)}")
    print(f"  dropped before the end    : {len(dropped)}")
    print()
    print(f"flits  attributed to survivors : {sum(hw_f[k] for k in survivors)}")
    print(f"flits  attributed to dropped   : {sum(hw_f[k] for k in dropped)}")
    print(f"packets attributed to survivors: {sum(hw_p[k] for k in survivors)}")
    print(f"packets attributed to dropped  : {sum(hw_p[k] for k in dropped)}")

    if log.is_file():
        text = log.read_text(errors="replace")
        mf, mp = TOTAL_FLITS.search(text), TOTAL_PACKETS.search(text)
        if mf and mp:
            nf, np_ = float(mf.group(1)), float(mp.group(1))
            gap_f = nf - sum(hw_f.values())
            gap_p = np_ - sum(hw_p.values())
            print()
            print(f"unattributed flits   : {gap_f:.0f}  ({gap_f/nf:.1%} of Noxim's total)")
            print(f"unattributed packets : {gap_p:.0f}  ({gap_p/np_:.1%} of Noxim's total)")
            if dropped:
                print(f"  -> {gap_p/len(dropped):.2f} packets per dropped flow")
                print("     (cause A predicts this is small - roughly the packets in")
                print("      flight when a flow left the table)")

    # --- cause (B) detector: long-scheduled flows with implausible counts ---
    print()
    print("flows scheduled for many epochs but reporting (almost) nothing:")
    suspects = []
    for k in hw_f:
        epochs_alive = last[k] - first[k] + 1
        if epochs_alive >= 3 and hw_p[k] == 0:
            suspects.append((k, epochs_alive, hw_f[k], hw_p[k]))
    if suspects:
        for k, e, fl, pk in sorted(suspects, key=lambda x: -x[1])[:15]:
            print(f"  {k}: alive {e} epochs, {fl} flits, {pk} packets")
        print(f"  ({len(suspects)} such flows)")
        print()
        print("  NOTE: zero-volume edges (pir=0) legitimately deliver nothing and")
        print("  will appear here. Cross-check against the pir=0 rows reported by")
        print("  stage 1 before treating these as evidence of cause (B).")
    else:
        print("  none - every long-lived flow delivered something.")
        print("  This is inconsistent with cause (B) (wrong-router sampling).")

    # --- decisive check --------------------------------------------------
    print()
    zero_survivors = [k for k in survivors if hw_p[k] == 0]
    print(f"survivor flows reporting zero packets: {len(zero_survivors)}")
    print("  Under cause (A) survivors are measured exactly, so a survivor with")
    print("  zero delivery is either a zero-volume edge or a flow whose window")
    print("  never opened - not a sampling error.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
