#!/usr/bin/env python3
"""Stretch a workload in time: multiply every task weight by a factor.

    python3 make_scaled_workload.py graph3.xml graph3_x100.xml --scale 100

A task's weight is its run time in cycles (an application runs for the sum of
its task weights), and a flow's injection rate is 0.001 x its edge volume,
independent of the weights. So scaling the weights only stretches the
schedule: every start, finish and run time is multiplied by the factor, while
the applications, their communication pattern, the per-cycle network load and
every placement decision stay the same. Only the node weights change; edge
volumes and everything else in the file are kept byte for byte.

Used to make graph3 long enough for Noxim's thermal model, which reports a
temperature once every 10,000 cycles (graph3 itself ends at 559 cycles).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

NODE = re.compile(r'(<node\s+title="t\d+_\d+"\s+label="[^"(]*\()(\d+)(\)")')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--scale", type=int, required=True,
                    help="integer factor for every task weight")
    args = ap.parse_args()
    if args.scale < 1:
        print("--scale must be a positive integer", file=sys.stderr)
        return 1

    text = args.src.read_text()
    count = 0

    def scaled(m):
        nonlocal count
        count += 1
        return f"{m.group(1)}{int(m.group(2)) * args.scale}{m.group(3)}"

    out = NODE.sub(scaled, text)
    nodes_total = len(re.findall(r"<node\s", text))
    if count == 0 or count != nodes_total:
        print(f"scaled {count} of {nodes_total} nodes - unexpected node format, "
              "nothing written", file=sys.stderr)
        return 1
    args.dst.write_text(out)
    print(f"{args.dst}: {count} task weights x {args.scale} "
          f"(edges and volumes unchanged)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
