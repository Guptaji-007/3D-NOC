#!/usr/bin/env python3
"""Give every application of a workload an arrival time.

    python3 make_arrivals.py <graph.xml> <arrivals.txt> [--load 0.8] [--seed 1]
                             [--order file|shuffle] [--cores 512]

The task-graph files say what each application is (tasks, run times,
traffic), not when it is launched, so every mapper treats them as all queued
at cycle 0. Then a static plan sees the whole workload in advance. With
arrival times (Li et al., TPDS 2019), applications join while others run and
a mapper has to decide with what is free at that moment.

Arrivals are a Poisson process (our choice: Li et al. map applications as they
arrive at run time but do not state an arrival distribution): the first arrives at
cycle 0 and the gaps between arrivals are random (exponential) with mean

    gap = (sum over applications of run time x tasks) / (cores x N x load)

  --load   offered load: the fraction of the chip's cores the workload keeps
           busy on average while applications are arriving. 1.0 = exactly
           enough work to fill the chip; above 1 applications must queue,
           well below 1 they rarely wait.
  --seed   the random gaps are drawn with this seed (reproducible)
  --order  the order applications arrive in: as listed in the file (default),
           or shuffled with the same seed

Output, one line per application: "<app id> <arrival cycle>", where the app id
is the one the mappers and ledgers use (graph tN = N + 1). Read by the three
mappers through MAPPER_ARRIVALS=<file>, and by compare_variants.sh through
ARRIVALS=<file>.
"""
from __future__ import annotations

import argparse
import random
import re
from collections import defaultdict
from pathlib import Path

NODE = re.compile(r'<node\s+title="t(\d+)_\d+"\s+label="[^"(]*\((\d+)\)"')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("graph", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--load", type=float, default=0.8)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--order", choices=("file", "shuffle"), default="file")
    ap.add_argument("--cores", type=int, default=512)
    args = ap.parse_args()
    if args.load <= 0:
        raise SystemExit("--load must be positive")

    runtime, tasks = defaultdict(int), defaultdict(int)
    for app, w in NODE.findall(args.graph.read_text()):
        runtime[int(app) + 1] += int(w)
        tasks[int(app) + 1] += 1
    if not runtime:
        raise SystemExit(f"{args.graph}: no tasks found")
    ids = sorted(runtime)
    rng = random.Random(args.seed)
    if args.order == "shuffle":
        rng.shuffle(ids)

    work = sum(runtime[a] * tasks[a] for a in ids)
    gap = work / (args.cores * len(ids) * args.load)
    arrivals, t = {}, 0.0
    for k, a in enumerate(ids):
        if k:
            t += rng.expovariate(1.0 / gap)
        arrivals[a] = round(t)

    lines = [f"# arrivals for {args.graph.name}: load {args.load:g}, seed {args.seed}, "
             f"order {args.order}, mean gap {gap:.1f} cycles",
             "# <app id> <arrival cycle>   (app id = graph tN + 1)"]
    lines += [f"{a} {arrivals[a]}" for a in sorted(arrivals)]
    args.output.write_text("\n".join(lines) + "\n")

    last = max(arrivals.values())
    print(f"{args.output}: {len(ids)} applications, mean gap {gap:.1f} cycles, "
          f"last arrival at {last}")
    print(f"  work / cores = {work / args.cores:.0f} cycles (no plan can finish "
          f"sooner); longest application {max(runtime.values())} cycles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
