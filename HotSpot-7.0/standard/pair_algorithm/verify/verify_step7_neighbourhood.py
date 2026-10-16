#!/usr/bin/env python3
"""STEP 7 - neighbourhood-aware heat and the hot-tile gate.

    python3 verify/verify_step7_neighbourhood.py --mapper ./new_program \\
        --graph <graph.xml> --ledger <static task_ledger.json> --generator <generate_epoch_traffic.py>

  K1 with both spreading weights 0 the heat is unchanged (step 3 reproduced)
  K2 the spreading arithmetic matches an independent hand calculation
  K3 with spreading on, new applications land further from a hot block -
     the heat around their tiles, not just on them, goes down
  G1 with the gate at g, no newly placed application sits on a tile whose
     heat is >= g, while without the gate some do (so the check can fail)
  G2 gate 0 gives byte-identical output to no gate
  G3 gated placement still never double-books a core or moves a running app
"""
from __future__ import annotations

import argparse
import importlib.util
import random
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import Checker, placement_problems, read_resume, run_mapper  # noqa


def load_generator(path: Path):
    spec = importlib.util.spec_from_file_location("gen", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapper", type=Path, required=True)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--generator", type=Path, required=True)
    ap.add_argument("--gate", type=float, default=0.9)
    args = ap.parse_args()

    c = Checker("STEP 7: neighbourhood heat + hot-tile gate")
    gen = load_generator(args.generator)
    mesh = {"gw": 16, "gl": 8, "gh": 4}
    gw, gl, gh = mesh["gw"], mesh["gl"], mesh["gh"]
    total = gw * gl * gh

    rng = random.Random(7)
    heat = {n: rng.random() for n in range(total)}
    c.check("K1 weights 0 leave heat unchanged",
            gen.spread_heat(heat, mesh, 0.0, 0.0) == heat)

    # hand calculation for one interior tile and one corner tile
    def node(x, y, z):
        return x + y * gw + z * gw * gl
    one = {n: 0.0 for n in range(total)}
    one[node(5, 4, 1)] = 1.0            # a single hot tile
    sp = gen.spread_heat(one, mesh, 0.5, 0.3)
    expect = {node(5, 4, 1): 1.0,
              node(6, 4, 1): 0.5 / 4, node(5, 5, 1): 0.5 / 4,   # lateral, 4 neighbours each
              node(5, 4, 2): 0.3 / 2, node(5, 4, 0): 0.3 / 2,   # vertical, 2 neighbours each
              node(0, 0, 0): 0.0}
    err = max(abs(sp[n] - v) for n, v in expect.items())
    c.check(f"K2 spreading matches a hand calculation (max error {err:.1e})", err < 1e-12)

    tmp = Path(tempfile.mkdtemp())
    mk = [sys.executable, str(Path(__file__).parent / "make_resume.py"), str(args.ledger)]

    # ---- K3: neighbourhood effect --------------------------------------
    base = tmp / "block.txt"
    subprocess.run(mk + [str(base), "--hot-block"], check=True)
    r = read_resume(base)
    pending = {a for a, s in r["S"].items() if s["status"] == "pending"}
    raw = r["H"]
    spread = gen.normalise(gen.spread_heat(raw, mesh, 1.0, 1.0))
    spread_file = tmp / "block_spread.txt"
    spread_file.write_text("\n".join(
        (f"H {l.split()[1]} {spread[int(l.split()[1])]:.6f}" if l.startswith("H ") else l)
        for l in base.read_text().splitlines()) + "\n")

    _, led_tile, _ = run_mapper(args.mapper, args.graph, base, ["--beta", "5"])
    _, led_near, _ = run_mapper(args.mapper, args.graph, spread_file, ["--beta", "5"])
    placed_tile = {a["id"] for a in led_tile["apps"] if a["id"] in pending}
    placed_near = {a["id"] for a in led_near["apps"] if a["id"] in pending}
    # Compare only applications placed in BOTH runs. Moving one application
    # changes the free space every later one sees, so the two runs can defer
    # different applications; averaging over different sets would compare
    # different workloads, not the two heat rules.
    common = placed_tile & placed_near
    around = gen.spread_heat(raw, mesh, 1.0, 1.0)

    def near_heat(led):
        """raw heat on and around the tiles of the commonly placed apps"""
        nodes = [tn["node"] for a in led["apps"] if a["id"] in common
                 for tn in a["task_nodes"]]
        if not nodes:
            return None, 0
        return sum(around[n] for n in nodes) / len(nodes), len(nodes)

    h_tile, n1 = near_heat(led_tile)
    h_near, n2 = near_heat(led_near)
    c.info(f"placed: tile-only {len(placed_tile)} apps, neighbourhood {len(placed_near)} "
           f"apps, in both {len(common)}")
    c.info(f"heat on+around the {len(common)} apps placed in both: tile-only "
           f"{h_tile}, neighbourhood-aware {h_near}")
    if h_tile is None or h_tile == 0:
        # tile-only placement already kept clear of the block, so there is
        # nothing for spreading to improve: report it rather than pass it
        c.info("K3 NOT EXERCISED: even tile-only heat kept every new app away "
               "from the hot block (the chip has room); needs a busier workload")
    else:
        c.effect("K3 neighbourhood-aware heat keeps new apps further from the hot block",
                h_near is not None and h_near < h_tile,
                f"tile-only {h_tile}, neighbourhood {h_near}")

    # ---- G1-G3: the gate ------------------------------------------------
    hot = tmp / "hot.txt"
    subprocess.run(mk + [str(hot), "--heat"], check=True)
    rh = read_resume(hot)
    pending = {a for a, s in rh["S"].items() if s["status"] == "pending"}

    def on_hot(led):
        return [(a["id"], tn["node"]) for a in led["apps"] if a["id"] in pending
                for tn in a["task_nodes"] if rh["H"].get(tn["node"], 0) >= args.gate]

    t0, led0, _ = run_mapper(args.mapper, args.graph, hot, [])
    tg0, _, _ = run_mapper(args.mapper, args.graph, hot, ["--heat-gate", "0"])
    tg, ledg, _ = run_mapper(args.mapper, args.graph, hot, ["--heat-gate", str(args.gate)])
    without, with_gate = on_hot(led0), on_hot(ledg)
    c.info(f"new-placement tiles at heat >= {args.gate}: no gate {len(without)}, "
           f"gate {len(with_gate)}")
    c.check(f"G1 with the gate, no new placement on a tile with heat >= {args.gate}",
            not with_gate, f"{with_gate[:6]}")
    c.check("G1 without the gate some do (the check can fail)", bool(without),
            "nothing landed on hot tiles even ungated - fixture too weak")
    c.check("G2 gate 0 is byte-identical to no gate", tg0 == t0)
    probs = placement_problems(ledg, rh["P"])
    c.check("G3 gated placement: no double-booked core, no running app moved",
            not probs, "\n".join(probs))
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
