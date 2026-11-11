#!/usr/bin/env python3
"""One workload mixing the PAIR paper's three standard benchmark families.

    python3 make_standard_mix.py standard_mix.xml \
        [--graph3-apps 20] [--vopd 6] [--mwd 6] [--dvopd 0] [--netrace dedup=2] \
        [--volume-scale 0.25] [--order-seed 1] [--cores 256]

Built from four standard files, each scaled down as in the earlier mixes:
  graph3.xml               random TGFF applications: the first N of its 50,
                           unchanged
  VOPD / DVOPD / MWD       the multimedia applications: copies, every
                           communication volume x --volume-scale (as in
                           make_multimedia_mix.py: their raw volumes would
                           otherwise make one source far busier than the rest)
  netrace (PARSEC)         copies of programs taken from netrace_mix.xml as
                           make_netrace_mix.py builds it with its defaults:
                           run times / 1,000,000, volumes on the same scale
                           as in the netrace_mix runs

Why no DVOPD by default: the published Onruntime program (not modified)
produces an empty plan on 8x8x4 for every mix that contains DVOPD (checked
with hpc/check_mix.sh on 11 November: graph3 + VOPD + DVOPD + dedup, and
graph3 + VOPD + DVOPD + MWD, both empty), and maps the same mixes without
DVOPD. MWD takes its place so every existing algorithm can be compared.

Task weights (run times) and graph shapes are not changed. The applications
are shuffled with --order-seed so the families arrive interleaved, and
renumbered t0, t1, ...; tasks keep their index within their application.
The summary shows the busiest source in packets/cycle (volume x 0.001, the
mappers' PIR): it must stay below the mappers' ceiling of 0.5, or every
mapper scales all rates down.
"""
from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
MM = HERE / "multimedia_benchmark"
PIR = 0.001

NODE = re.compile(r'<node\s+title="t(\d+)_(\d+)"\s+label="[^"(]*\(([\d.]+)\)"')
EDGE = re.compile(r'<edge\s+sourcename="t(\d+)_(\d+)"\s+targetname="t(\d+)_(\d+)"'
                  r'\s+label="\(([\d.]+)\)"')


def read_apps(path: Path) -> dict[int, tuple[list, list]]:
    """app id -> (nodes [(task, weight)], edges [(src, dst, volume)])"""
    text = path.read_text()
    apps: dict[int, tuple[list, list]] = defaultdict(lambda: ([], []))
    for a, k, w in NODE.findall(text):
        apps[int(a)][0].append((int(k), int(float(w))))
    for a, s, b, d, v in EDGE.findall(text):
        if a != b:
            raise SystemExit(f"{path}: edge between applications t{a} and t{b}")
        apps[int(a)][1].append((int(s), int(d), float(v)))
    if not apps:
        raise SystemExit(f"{path}: no tasks found")
    return dict(apps)


def netrace_programs() -> dict[str, tuple[list, list]]:
    """program name -> application, as in netrace_mix.xml (script defaults)"""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "netrace_mix.xml"
        run = subprocess.run([sys.executable, str(HERE / "make_netrace_mix.py"), str(out)],
                             capture_output=True, text=True, check=True)
        order = next(l.split(":", 1)[1].split() for l in run.stdout.splitlines()
                     if l.startswith("arrival order:"))
        apps = read_apps(out)
    return {name: apps[i] for i, name in enumerate(order)}


def scaled(edges: list, factor: float) -> list:
    return [(s, d, max(1, round(v * factor))) for s, d, v in edges]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path)
    ap.add_argument("--graph3-apps", type=int, default=20)
    ap.add_argument("--vopd", type=int, default=6)
    ap.add_argument("--dvopd", type=int, default=0)
    ap.add_argument("--mwd", type=int, default=6)
    ap.add_argument("--netrace", default="dedup=2",
                    help="program=copies[,program=copies...] from netrace_mix")
    ap.add_argument("--volume-scale", type=float, default=0.25,
                    help="multimedia volumes x this (as make_multimedia_mix.py)")
    ap.add_argument("--order-seed", type=int, default=1)
    ap.add_argument("--cores", type=int, default=256, help="chip size, for the summary")
    args = ap.parse_args()

    parts = []                                      # (family, name, nodes, edges)
    g3 = read_apps(HERE / "graph3.xml")
    if args.graph3_apps > len(g3):
        raise SystemExit(f"graph3.xml has only {len(g3)} applications")
    for a in sorted(g3)[:args.graph3_apps]:
        parts.append(("graph3", f"graph3 t{a}", g3[a][0], [(s, d, v) for s, d, v in g3[a][1]]))
    for name, count, f in (("VOPD", args.vopd, "VOPD_task_graph.xml"),
                           ("DVOPD", args.dvopd, "DVOPD_task_graph.xml"),
                           ("MWD", args.mwd, "MWD_task_graph.xml")):
        (app,) = read_apps(MM / f).values()
        parts += [("multimedia", name, app[0], scaled(app[1], args.volume_scale))] * count
    progs = netrace_programs() if args.netrace else {}
    for item in filter(None, args.netrace.split(",")):
        name, _, count = item.partition("=")
        if name not in progs:
            raise SystemExit(f"unknown netrace program {name!r}; choose from {sorted(progs)}")
        parts += [("netrace", name, *progs[name])] * int(count or 1)
    random.Random(args.order_seed).shuffle(parts)

    out = ["<?xml version='1.0' encoding='utf-8'?>", "<graph><nodes>"]
    edge_lines, tasks, busiest = [], 0, (0.0, "")
    for app, (_, name, nodes, edges) in enumerate(parts):
        for k, w in nodes:
            out.append(f'<node title="t{app}_{k}" label="t{app}_{k} ({w})" />')
        tasks += len(nodes)
        load = defaultdict(float)
        for s, d, v in edges:
            if v != int(v):
                raise SystemExit(f"{name}: volume {v} is not a whole number (the mappers use stoi)")
            edge_lines.append(f'<edge sourcename="t{app}_{s}" targetname="t{app}_{d}" '
                              f'label="({int(v)})" />')
            load[s] += v
        if load and max(load.values()) > busiest[0]:
            busiest = (max(load.values()), name)
    out += ["</nodes><edges>"] + edge_lines + ["</edges></graph>"]
    args.output.write_text("\n".join(out) + "\n")

    fam = defaultdict(lambda: [0, 0])
    for family, _, nodes, _ in parts:
        fam[family][0] += 1
        fam[family][1] += len(nodes)
    print(f"{args.output}: {len(parts)} applications, {tasks} tasks "
          f"({tasks / args.cores:.2f}x the {args.cores} cores), {len(edge_lines)} edges")
    for family, (n, t) in fam.items():
        print(f"  {family:<11} {n:3d} applications, {t:4d} tasks")
    rate = busiest[0] * PIR
    print(f"busiest source: {rate:.3f} packets/cycle ({busiest[1]}); mapper ceiling 0.5"
          + ("" if rate < 0.5 else "  WARNING: above the ceiling, every mapper scales rates down"))
    print("arrival order: " + " ".join(n.split()[0][0] if n.startswith("graph3") else n
                                       for _, n, _, _ in parts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
