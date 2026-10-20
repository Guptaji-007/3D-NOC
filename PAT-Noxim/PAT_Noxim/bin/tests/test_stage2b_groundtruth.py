#!/usr/bin/env python3
"""STAGE 2b - measurement ground truth.

Every other test checks that the artifacts are *self-consistent*. That is not
the same as correct: if getReceivedPacketsFromSource() read the wrong counter,
all of them would still pass on consistently-wrong numbers.

This cross-checks the per-flow measurements written by our new code against
Noxim's own independently-computed end-of-run statistics, which our code does
not touch. Agreement between two separately-derived numbers is evidence the
measurement is real.

    python3 test_stage2b_groundtruth.py [--bin-dir .] [--log epoch_run.log]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (Checker, STATE_RE, default_bin_dir,  # noqa: E402
                    load_json, numbered)

TOTAL_FLITS = re.compile(r"Total received flits\s*:\s*([\d.eE+-]+)")
TOTAL_PACKETS = re.compile(r"Total received packets\s*:\s*([\d.eE+-]+)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--excess-tolerance", type=float, default=0.001,
                    help="allowed overshoot; attributing MORE than Noxim counted "
                         "is always a bug, so this is near-zero")
    ap.add_argument("--shortfall-tolerance", type=float, default=0.10,
                    help="allowed undershoot. A flow is only reported while it "
                         "is in the active table, so packets still in flight "
                         "when it is dropped are never captured. This is "
                         "expected, bounded by network latency, and safe: "
                         "under-counting delivery can only delay a completion "
                         "decision, never cause a false one")
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    log = args.log or (bd / "epoch_run.log")
    epoch_dir = bd / "epoch_traffic"

    c = Checker("STAGE 2b", "Measurement ground truth: our counters vs Noxim's own stats")

    states = numbered(str(epoch_dir / "runtime_state_epoch_*.json"), STATE_RE)
    if not states:
        c.skip(f"no runtime_state files in {epoch_dir}")
        return c.report()
    if not log.is_file():
        c.skip(f"{log} not found - re-run noxim redirecting output to it")
        return c.report()

    text = log.read_text(errors="replace")
    mf, mp = TOTAL_FLITS.search(text), TOTAL_PACKETS.search(text)
    c.check("S2b.1", "Noxim's end-of-run statistics are present in the log",
            bool(mf and mp), f"log={log}")
    if not (mf and mp):
        return c.report()

    noxim_flits = float(mf.group(1))
    noxim_packets = float(mp.group(1))

    # High-water mark per flow across the whole run. A flow vanishes from the
    # state files once its application is dropped, so the last state alone is
    # not the total - we must accumulate maxima across every epoch. Noxim also
    # writes runtime_state_final.json at the very end of the run: it adds what
    # still-listed flows delivered after the last epoch boundary (the drain).
    hw_flits: dict[tuple[int, int], int] = {}
    hw_packets: dict[tuple[int, int], int] = {}
    snapshots = [p for _, p in states]
    if (epoch_dir / "runtime_state_final.json").is_file():
        snapshots.append(epoch_dir / "runtime_state_final.json")
    for p in snapshots:
        for f in load_json(p)["flows"]:
            k = (f["src"], f["dst"])
            hw_flits[k] = max(hw_flits.get(k, 0), int(f["received_flits"]))
            hw_packets[k] = max(hw_packets.get(k, 0), int(f["received_packets"]))

    ours_flits = sum(hw_flits.values())
    ours_packets = sum(hw_packets.values())

    # Our per-flow sum can never EXCEED Noxim's global total: every flit we
    # attribute to a flow was counted once by the destination router.
    # Overshoot is the serious direction: we would be attributing traffic to a
    # flow that the destination router never counted, i.e. reading the wrong
    # counter or double-counting.
    c.check("S2b.2", "per-flow flit total does not exceed Noxim's global total",
            ours_flits <= noxim_flits * (1 + args.excess_tolerance),
            f"ours={ours_flits} > noxim={noxim_flits} - we are attributing "
            "traffic the routers never received")
    c.check("S2b.3", "per-flow packet total does not exceed Noxim's global total",
            ours_packets <= noxim_packets * (1 + args.excess_tolerance),
            f"ours={ours_packets} > noxim={noxim_packets}")

    # And it should account for essentially all of it: all traffic here is
    # table-driven, so anything Noxim counted should belong to a tracked flow.
    # A large shortfall means flows are being missed - e.g. sampled from the
    # wrong router, or dropped from the state before their delivery landed.
    def rel(a, b):
        return abs(a - b) / b if b else (0.0 if a == 0 else 1.0)

    gap_f, gap_p = rel(ours_flits, noxim_flits), rel(ours_packets, noxim_packets)
    tol = args.shortfall_tolerance
    c.check("S2b.4", f"per-flow flit total accounts for Noxim's total within "
                     f"{tol:.0%} (ours={ours_flits}, noxim={noxim_flits}, "
                     f"gap={gap_f:.1%})",
            gap_f <= tol,
            "a shortfall this large is beyond the in-flight tail; check whether "
            "delivery is being sampled from the wrong router "
            "(run diagnose_shortfall.py)")
    c.check("S2b.5", f"per-flow packet total accounts for Noxim's total within "
                     f"{tol:.0%} (ours={ours_packets}, noxim={noxim_packets}, "
                     f"gap={gap_p:.1%})",
            gap_p <= tol,
            "packets lag flits because a partially-arrived packet contributes "
            "flits but no tail, so its packet is not counted yet")

    # Internal: a packet is >= 1 flit, so globally too.
    c.check("S2b.6", "global packet count does not exceed global flit count",
            ours_packets <= ours_flits,
            f"packets={ours_packets} flits={ours_flits}")

    print(f"\n  our measurement : {ours_flits} flits / {ours_packets} packets "
          f"across {len(hw_flits)} flows")
    print(f"  Noxim's own     : {noxim_flits:.0f} flits / {noxim_packets:.0f} packets")
    print(f"  agreement       : flits {100*(1-gap_f):.1f}%, packets {100*(1-gap_p):.1f}%")
    if 0 < gap_p:
        print("  shortfall direction is expected: a flow stops being reported once")
        print("  its application is dropped, so packets still in flight at that")
        print("  moment are never captured. Under-counting can only delay a")
        print("  completion decision, never cause a false one.")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
