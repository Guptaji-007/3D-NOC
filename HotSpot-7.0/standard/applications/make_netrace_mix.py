#!/usr/bin/env python3
"""Build a runnable multi-application workload from the netrace (PARSEC) traces.

    python3 make_netrace_mix.py netrace_mix.xml \\
        [--apps blackscholes,bodytrack,...] [--copies 1] [--order-seed 1] \\
        [--time-divisor 1000000] [--busiest 0.135] [--pir 0.001]

Each file in netrace_benchmark/ is ONE application of 64 tasks, every task
talking to every other one (4032 edges), with task weights in the millions of
cycles (dedup alone runs for 348,839,544). That cannot be simulated, and a
single application is placed once at cycle 0, so a run-time placement method
has nothing to decide. This script shrinks the traces and combines them.

  --apps          which traces (default: all 8; 8 x 64 tasks = the 512 cores)
  --copies        copies of each (2 oversubscribes the chip, so later
                  applications wait for earlier ones)
  --order-seed    the applications are shuffled with this seed (reproducible)
  --time-divisor  every task weight is divided by this. An application runs
                  for the sum of its task weights, so this shrinks every run
                  time by the same factor and keeps their ratios (canneal
                  stays 13x longer than swaptions). Rounded per application
                  so that its run time is exactly round(original / divisor).
  --busiest       injection rate, in packets/cycle, of the busiest source
                  in the whole mix. All volumes are multiplied by ONE factor,
                  so every flow keeps its rate relative to every other flow,
                  in its own application and across applications. 0.135 is
                  the regime of graph3 and the multimedia mix.
  --pir           the mappers' rate per unit of volume (rate = volume x pir).
                  Must equal the PIR the mappers are built with (0.001).

Volumes must be whole numbers (the mappers read them with stoi). Each
source's flows are rounded together (largest remainder), so every source
injects exactly its share of the load; only how that load is split over its
63 destinations is quantised. Flows that round to 0 are left out. The
fidelity of the result is printed per application: how far the rounded flows
are from the exact ones. At pir 0.001 the busiest source has only
busiest / pir = 135 units to split over 63 flows, so the split is coarse; a
smaller pir (with the mappers built to match) makes it exact.
"""
from __future__ import annotations

import argparse
import math
import random
import re
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent / "netrace_benchmark"
APPS = ["blackscholes", "bodytrack", "canneal", "dedup", "ferret",
        "fluidanimate", "swaptions", "vips"]
NODE = re.compile(r'<node\s+title="t\d+_(\d+)"\s+label="[^"(]*\(([\d.]+)\)"')
EDGE = re.compile(r'<edge\s+sourcename="t\d+_(\d+)"\s+targetname="t\d+_(\d+)"'
                  r'\s+label="\(([\d.]+)\)"')


def read_graph(path: Path):
    text = path.read_text()
    nodes = [(int(k), float(w)) for k, w in NODE.findall(text)]
    edges = [(int(s), int(d), float(v)) for s, d, v in EDGE.findall(text)]
    if not nodes or not edges:
        raise SystemExit(f"{path}: no tasks or edges found")
    return nodes, edges


def largest_remainder(exact: list[float], total: int) -> list[int]:
    """Integers that sum to `total`, each within 1 of its exact value."""
    out = [math.floor(x) for x in exact]
    order = sorted(range(len(exact)), key=lambda i: exact[i] - out[i], reverse=True)
    for i in order[:max(0, total - sum(out))]:
        out[i] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path)
    ap.add_argument("--apps", default=",".join(APPS))
    ap.add_argument("--copies", type=int, default=1)
    ap.add_argument("--order-seed", type=int, default=1)
    ap.add_argument("--time-divisor", type=float, default=1e6)
    ap.add_argument("--busiest", type=float, default=0.135)
    ap.add_argument("--pir", type=float, default=0.001)
    args = ap.parse_args()

    names = args.apps.split(",")
    for n in names:
        if n not in APPS:
            raise SystemExit(f"unknown trace {n!r}; choose from {APPS}")
    graphs = {n: read_graph(HERE / f"{n}.xml") for n in names}
    kinds = names * args.copies
    random.Random(args.order_seed).shuffle(kinds)

    # one volume factor for the whole mix: the busiest source gets --busiest
    busiest = max(sum(v for s, _, v in edges if s == src)
                  for _, edges in graphs.values() for src, _, _ in edges)
    factor = args.busiest / (args.pir * busiest)

    out = ["<?xml version='1.0' encoding='utf-8'?>", "<graph><nodes>"]
    edge_lines, report = [], {}
    for app, kind in enumerate(kinds):
        nodes, edges = graphs[kind]
        runtime = round(sum(w for _, w in nodes) / args.time_divisor)
        weights = largest_remainder([w / args.time_divisor for _, w in nodes], runtime)
        weights = [max(1, w) for w in weights]
        for (k, _), w in zip(nodes, weights):
            out.append(f'<node title="t{app}_{k}" label="t{app}_{k} ({w})" />')

        by_src = defaultdict(list)
        for s, d, v in edges:
            by_src[s].append((d, v * factor))
        kept = err = exact_total = 0.0
        flows = 0
        for s, dests in by_src.items():
            exact = [x for _, x in dests]
            rounded = largest_remainder(exact, round(sum(exact)))
            for (d, x), r in zip(dests, rounded):
                err += abs(r - x)
                exact_total += x
                if r >= 1:
                    flows += 1
                    kept += r
                    edge_lines.append(f'<edge sourcename="t{app}_{s}" '
                                      f'targetname="t{app}_{d}" label="({r})" />')
        report.setdefault(kind, (sum(weights), flows, len(edges),
                                 kept / exact_total, err / exact_total))
    out += ["</nodes><edges>"] + edge_lines + ["</edges></graph>"]
    args.output.write_text("\n".join(out) + "\n")

    tasks = sum(len(graphs[k][0]) for k in kinds)
    print(f"{args.output}: {len(kinds)} applications, {tasks} tasks "
          f"({tasks / 512:.2f}x the 512 cores), {len(edge_lines)} edges; "
          f"weights / {args.time_divisor:g}, busiest source "
          f"{args.busiest:g} packets/cycle at pir {args.pir:g}")
    print(f"  {'application':<14}{'run time':>9}{'flows kept':>12}"
          f"{'volume kept':>13}{'flow error':>12}")
    for kind, (rt, flows, total, kept, err) in report.items():
        print(f"  {kind:<14}{rt:>9}{f'{flows}/{total}':>12}{kept:>13.1%}{err:>12.1%}")
    print("  flow error = sum |rounded - exact| / exact volume (0 = the trace's "
          "pattern exactly)")
    print("arrival order: " + " ".join(kinds))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
