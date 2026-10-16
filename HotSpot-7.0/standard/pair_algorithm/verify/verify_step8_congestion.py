#!/usr/bin/env python3
"""STEP 8 - the congestion term (gamma).

    python3 verify/verify_step8_congestion.py --mapper ./new_program \\
        --graph <graph.xml> --ledger <static task_ledger.json> [--run <harness run>]

  C1 the mapper loads every C value exactly (--dump-congestion)
  C2 gamma = 0 with congestion present is byte-identical to no congestion
  C3 raising gamma never moves new placements into busier regions, and the
     largest gamma lands in quieter regions than gamma = 0
  C4 no core double-booked, no running application moved, at every gamma
  C5 (with --run) the generator's C values equal an independent
     recomputation from Noxim's router counters
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import (Checker, epoch_dir, placement_problems, read_resume,  # noqa
                     resumes, run_mapper, states)


def read_c(path: Path) -> dict[int, float]:
    out = {}
    for line in path.read_text().splitlines():
        f = line.split()
        if f and f[0] == "C":
            out[int(f[1])] = float(f[2])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapper", type=Path, required=True)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--gammas", default="0,1,5,20")
    ap.add_argument("--run", type=Path)
    ap.add_argument("--smoothing", type=float, default=0.5)
    args = ap.parse_args()
    gammas = [float(g) for g in args.gammas.split(",")]

    c = Checker("STEP 8: congestion term")
    tmp = Path(tempfile.mkdtemp())
    res = tmp / "congested.txt"
    subprocess.run([sys.executable, str(Path(__file__).parent / "make_resume.py"),
                    str(args.ledger), str(res), "--congestion"], check=True)
    r = read_resume(res)
    cong = read_c(res)
    pending = {a for a, s in r["S"].items() if s["status"] == "pending"}
    mesh = json.loads(args.ledger.read_text())["mesh"]
    gw, gl = mesh["gw"], mesh["gl"]

    dump = tmp / "c.txt"
    run_mapper(args.mapper, args.graph, res, ["--dump-congestion", str(dump)])
    loaded = {int(a): float(b) for a, b in (l.split() for l in dump.read_text().splitlines())}
    err = max(abs(loaded[n] - v) for n, v in cong.items())
    c.check(f"C1 mapper loaded every C value exactly (max error {err:.1e})", err < 1e-6)

    stripped = tmp / "no_c.txt"
    stripped.write_text("\n".join(l for l in res.read_text().splitlines()
                                  if not l.startswith("C ")) + "\n")
    with_c, _, _ = run_mapper(args.mapper, args.graph, res, [])
    without, _, _ = run_mapper(args.mapper, args.graph, stripped, [])
    c.check("C2 gamma = 0: congestion present vs absent is byte-identical", with_c == without)

    def box_load(led):
        """mean congestion over each new app's bounding box (both layers)"""
        vals = []
        for a in led["apps"]:
            if a["id"] not in pending or not a["task_nodes"]:
                continue
            xs = [tn["node"] % gw for tn in a["task_nodes"]]
            ys = [(tn["node"] // gw) % gl for tn in a["task_nodes"]]
            cells = [cong.get(x + y * gw, 0.0)
                     for x in range(min(xs), max(xs) + 1)
                     for y in range(min(ys), max(ys) + 1)]
            vals.append(sum(cells) / len(cells))
        return (sum(vals) / len(vals) if vals else None), len(vals)

    rows = []
    for g in gammas:
        _, led, _ = run_mapper(args.mapper, args.graph, res, ["--gamma", str(g)])
        load, n = box_load(led)
        rows.append((g, n, load))
        probs = placement_problems(led, r["P"])
        c.check(f"C4 gamma={g:g}: no double-booked core, no running app moved",
                not probs, "\n".join(probs))

    loads = [l for _, _, l in rows]
    if any(l is None for l in loads):
        c.check("C3 the congested epoch places applications", False,
                "no app placed - check that --ledger belongs to --graph")
    else:
        mono = all(b <= a + 1e-9 for a, b in zip(loads, loads[1:]))
        c.effect("C3 raising gamma never moves new placements into busier regions",
                mono, " -> ".join(f"{l:.3f}" for l in loads))
        if loads[0] <= min(cong.values()) + 1e-9:
            c.info("C3 NOT EXERCISED: at gamma = 0 every new app already sits in "
                   "the quietest region")
        else:
            c.effect("C3 largest gamma lands in quieter regions than gamma = 0",
                    loads[-1] < loads[0] - 1e-9, f"{loads[0]:.3f} -> {loads[-1]:.3f}")
    c.info("")
    c.info(f"{'gamma':>6} {'placed':>7} {'mean box congestion':>20}")
    for g, n, l in rows:
        c.info(f"{g:>6g} {n:>7} {('-' if l is None else f'{l:.3f}'):>20}")
    c.info("(left half congested = 1.0, right half 0.05)")

    if args.run:
        d = epoch_dir(args.run)
        snaps, ema, prev = {}, {}, None
        for n, p in states(d).items():
            rt = json.loads(p.read_text()).get("routers")
            if not rt:
                continue
            now = {int(x["node"]): float(x["router_dyn"]) for x in rt}
            new = {}
            for k, v in now.items():
                delta = max(0.0, v - (prev or {}).get(k, 0.0))
                new[k] = args.smoothing * delta + (1 - args.smoothing) * ema.get(k, delta)
            ema, prev = new, now
            top = max(ema.values(), default=0.0)
            snaps[n] = {k: (v / top if top > 0 else 0.0) for k, v in ema.items()}
        worst, count = 0.0, 0
        for n, p in resumes(d).items():
            got = read_c(p)
            if n in snaps:
                for k, v in got.items():
                    worst = max(worst, abs(v - snaps[n].get(k, 0.0)))
                    count += 1
        c.check(f"C5 C lines equal an independent recomputation "
                f"({count} values, max error {worst:.1e})", count > 0 and worst <= 1e-5)
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
