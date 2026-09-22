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
from common import Checker, STATE_RE, load_json, numbered  # noqa: E402

TOTAL_FLITS = re.compile(r"Total received flits\s*:\s*([\d.eE+-]+)")
TOTAL_PACKETS = re.compile(r"Total received packets\s*:\s*([\d.eE+-]+)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=Path("."))
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--tolerance", type=float, default=0.02,
                    help="allowed relative gap between the two totals")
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
    # not the total - we must accumulate maxima across every epoch.
    hw_flits: dict[tuple[int, int], int] = {}
    hw_packets: dict[tuple[int, int], int] = {}
    for _, p in states:
        for f in load_json(p)["flows"]:
            k = (f["src"], f["dst"])
            hw_flits[k] = max(hw_flits.get(k, 0), int(f["received_flits"]))
            hw_packets[k] = max(hw_packets.get(k, 0), int(f["received_packets"]))

    ours_flits = sum(hw_flits.values())
    ours_packets = sum(hw_packets.values())

    # Our per-flow sum can never EXCEED Noxim's global total: every flit we
    # attribute to a flow was counted once by the destination router.
    c.check("S2b.2", "per-flow flit total does not exceed Noxim's global total",
            ours_flits <= noxim_flits * (1 + args.tolerance),
            f"ours={ours_flits} > noxim={noxim_flits}")
    c.check("S2b.3", "per-flow packet total does not exceed Noxim's global total",
            ours_packets <= noxim_packets * (1 + args.tolerance),
            f"ours={ours_packets} > noxim={noxim_packets}")

    # And it should account for essentially all of it: all traffic here is
    # table-driven, so anything Noxim counted should belong to a tracked flow.
    # A large shortfall means flows are being missed - e.g. sampled from the
    # wrong router, or dropped from the state before their delivery landed.
    def rel(a, b):
        return abs(a - b) / b if b else (0.0 if a == 0 else 1.0)

    gap_f, gap_p = rel(ours_flits, noxim_flits), rel(ours_packets, noxim_packets)
    c.check("S2b.4", f"per-flow flit total accounts for Noxim's total "
                     f"(ours={ours_flits}, noxim={noxim_flits}, gap={gap_f:.1%})",
            gap_f <= args.tolerance,
            "a shortfall means delivery is being measured on the wrong flows, "
            "or flows leave the table before their traffic is counted")
    c.check("S2b.5", f"per-flow packet total accounts for Noxim's total "
                     f"(ours={ours_packets}, noxim={noxim_packets}, gap={gap_p:.1%})",
            gap_p <= args.tolerance, "")

    # Internal: a packet is >= 1 flit, so globally too.
    c.check("S2b.6", "global packet count does not exceed global flit count",
            ours_packets <= ours_flits,
            f"packets={ours_packets} flits={ours_flits}")

    print(f"\n  our measurement : {ours_flits} flits / {ours_packets} packets "
          f"across {len(hw_flits)} flows")
    print(f"  Noxim's own     : {noxim_flits:.0f} flits / {noxim_packets:.0f} packets")
    print(f"  agreement       : flits {100*(1-gap_f):.1f}%, packets {100*(1-gap_p):.1f}%")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
