#!/usr/bin/env python3
"""Build a multi-application workload from the multimedia task graphs.

    python3 make_multimedia_mix.py multimedia_mix.xml \\
        [--mix DVOPD=12,VOPD=16,MWD=20] [--order-seed 1] [--volume-scale 0.25]

Each file in multimedia_benchmark/ is ONE application (DVOPD: 32 tasks,
VOPD: 16, MWD: 10). On its own a single application is placed once at cycle 0,
so a run-time placement method has nothing to decide. A mix of several copies
that needs more cores than the chip has (512) makes later applications wait
for earlier ones to finish, which is the situation the method is built for.

  --mix           how many copies of each graph
  --order-seed    the copies are shuffled with this seed (reproducible), so
                  the three kinds arrive interleaved rather than in blocks
  --volume-scale  multiplies every communication volume (rounded, min 1).
                  The mapper turns volume into injection rate as
                  rate = volume x 0.001, but clamps so the busiest source sends
                  at most 0.5 packets/cycle. The raw multimedia volumes (up to
                  540) hit that clamp, which would scale every rate by
                  0.5/540 regardless of this option; 0.25 keeps the busiest
                  source at 0.135, in the same regime as graph3.

Task weights (= run time in cycles) are left unchanged. Applications are
renumbered t0, t1, ...; tasks keep their index within the application.
"""
from __future__ import annotations

import argparse
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent / "multimedia_benchmark"
FILES = {"DVOPD": "DVOPD_task_graph.xml", "VOPD": "VOPD_task_graph.xml",
         "MWD": "MWD_task_graph.xml"}


def read_graph(path: Path):
    text = path.read_text()
    nodes = [(int(k), int(float(w))) for _, k, w in
             re.findall(r'<node\s+title="t(\d+)_(\d+)"\s+label="[^"(]*\(([\d.]+)\)"', text)]
    edges = [(int(s), int(d), float(v)) for _, s, _, d, v in
             re.findall(r'<edge\s+sourcename="t(\d+)_(\d+)"\s+targetname="t(\d+)_(\d+)"'
                        r'\s+label="\(([\d.]+)\)"', text)]
    if not nodes:
        raise SystemExit(f"{path}: no tasks found")
    return nodes, edges


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path)
    ap.add_argument("--mix", default="DVOPD=12,VOPD=16,MWD=20")
    ap.add_argument("--order-seed", type=int, default=1)
    ap.add_argument("--volume-scale", type=float, default=0.25)
    args = ap.parse_args()

    kinds = []
    for part in args.mix.split(","):
        name, _, count = part.partition("=")
        if name not in FILES:
            raise SystemExit(f"unknown graph {name!r}; choose from {sorted(FILES)}")
        kinds += [name] * int(count)
    random.Random(args.order_seed).shuffle(kinds)

    graphs = {n: read_graph(HERE / f) for n, f in FILES.items()}
    out = ["<?xml version='1.0' encoding='utf-8'?>", "<graph><nodes>"]
    edge_lines, tasks, rounded = [], 0, 0
    for app, kind in enumerate(kinds):
        nodes, edges = graphs[kind]
        for k, w in nodes:
            out.append(f'<node title="t{app}_{k}" label="t{app}_{k} ({w})" />')
            tasks += 1
        for s, d, v in edges:
            scaled = max(1, round(v * args.volume_scale))
            rounded += scaled != v * args.volume_scale
            edge_lines.append(f'<edge sourcename="t{app}_{s}" targetname="t{app}_{d}" '
                              f'label="({scaled})" />')
    out += ["</nodes><edges>"] + edge_lines + ["</edges></graph>"]
    args.output.write_text("\n".join(out) + "\n")

    counts = {n: kinds.count(n) for n in FILES}
    print(f"{args.output}: {len(kinds)} applications ({counts}), {tasks} tasks "
          f"({tasks / 512:.2f}x the 512 cores), {len(edge_lines)} edges, "
          f"volumes x{args.volume_scale:g} ({rounded} rounded to an integer)")
    print("arrival order: " + " ".join(k[0] for k in kinds))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
