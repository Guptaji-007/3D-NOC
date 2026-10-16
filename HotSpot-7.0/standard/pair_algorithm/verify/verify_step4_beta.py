#!/usr/bin/env python3
"""STEP 4 - the heat term steers placement away from hot tiles, safely.

    python3 verify/verify_step4_beta.py --mapper ./new_program \\
        --baseline-mapper ./baseline_program --graph <graph.xml> \\
        --ledger verify_out/step0/<graph>/static_baseline/task_ledger.json

Builds one resume epoch with a synthetic hot quadrant (make_resume.py --heat),
then runs the mapper at increasing beta. For the applications placed in that
epoch it reports the mean heat of the tiles they land on and the
communication-weighted distance of their flows - the trade-off beta controls.

  B1 beta = 0 reproduces the previous algorithm exactly
  B2 mean heat of new placements never rises as beta rises, and is lower at
     the largest beta than at beta = 0
  B3 no core is ever given to two tasks
  B4 running applications keep exactly their pinned cores
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import (Checker, arming_log, epoch_dir, ledgers,  # noqa
                     read_resume, resumes, summary)


def placement_heat(run: Path) -> tuple[float, int]:
    """Mean measured heat of the tiles applications were placed on, each
    taken from the heat map of the epoch in which it was placed."""
    d = epoch_dir(run)
    res, led = resumes(d), ledgers(d)
    total, count = 0.0, 0
    for rec in arming_log(d):
        n = rec["epoch"]
        if n not in res or n not in led or not rec.get("placed"):
            continue
        heat = read_resume(res[n])["H"]
        apps = {a["id"]: a for a in json.loads(led[n].read_text())["apps"]}
        for a in rec["placed"]:
            for tn in apps.get(a, {}).get("task_nodes", []):
                total += heat.get(tn["node"], 0.0)
                count += 1
    return (total / count if count else 0.0), count


def run(mapper: Path, graph: Path, resume: Path, extra: list[str]) -> tuple[bytes, dict]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAPPER_")}
    subprocess.run([str(mapper.resolve()), str(graph.resolve()),
                    "--resume", str(resume), "--start", "100", "--epoch", "100",
                    "--epoch-index", "1", *extra],
                   cwd=mapper.resolve().parent, env=env, capture_output=True,
                   check=True)
    m = mapper.resolve().parent / "mapping"
    return (m / "test_traffic.txt").read_bytes(), json.loads(
        (m / "task_ledger.json").read_text())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapper", type=Path, required=True)
    ap.add_argument("--baseline-mapper", type=Path)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--betas", default="0,0.5,1,2,5,20")
    ap.add_argument("--run-beta0", type=Path,
                    help="harness run with heat, beta = 0 (for the whole-run check)")
    ap.add_argument("--run-beta", type=Path,
                    help="same harness run with beta > 0")
    args = ap.parse_args()
    betas = [float(b) for b in args.betas.split(",")]

    c = Checker("STEP 4: heat-aware placement (beta sweep)")
    tmp = Path(tempfile.mkdtemp())
    resume = tmp / "resume_hot.txt"
    subprocess.run([sys.executable, str(Path(__file__).parent / "make_resume.py"),
                    str(args.ledger), str(resume), "--heat"], check=True)
    r = read_resume(resume)
    heat = r["H"]
    pending = {a for a, s in r["S"].items() if s["status"] == "pending"}
    mesh = json.loads(args.ledger.read_text())["mesh"]
    gw, gl = mesh["gw"], mesh["gl"]

    def xyz(n):
        return n % gw, (n // gw) % gl, n // (gw * gl)

    def dist(a, b):
        return sum(abs(p - q) for p, q in zip(xyz(a), xyz(b)))

    rows, outputs = [], {}
    for beta in betas:
        table, led = run(args.mapper, args.graph, resume, ["--beta", str(beta)])
        outputs[beta] = (table, led)
        new = [a for a in led["apps"] if a["id"] in pending]
        nodes = [tn["node"] for a in new for tn in a["task_nodes"]]
        mean_heat = sum(heat.get(n, 0.0) for n in nodes) / len(nodes) if nodes else 0.0
        wd = []
        for a in new:
            vol = sum(e["comm_volume"] for e in a["edges"])
            if vol > 0:
                wd.append(sum(e["comm_volume"] * dist(e["src_node"], e["dst_node"])
                              for e in a["edges"]) / vol)
        rows.append((beta, len(new), len(pending) - len(new), mean_heat,
                     sum(wd) / len(wd) if wd else 0.0))

        # B3: no core double-booked. The schedule may time-share a core
        # between applications that run at different times, so a clash is
        # two applications on one core with OVERLAPPING windows.
        span = {a["id"]: (min(e["window_on"] for e in a["edges"]),
                          max(e["window_off"] for e in a["edges"]))
                for a in led["apps"] if a["edges"]}
        users, clash = {}, []
        for a in led["apps"]:
            for tn in a["task_nodes"]:
                users.setdefault(tn["node"], []).append(a["id"])
        for node, ids in users.items():
            for i, x in enumerate(ids):
                for y in ids[i + 1:]:
                    if x in span and y in span and \
                            span[x][0] < span[y][1] and span[y][0] < span[x][1]:
                        clash.append(f"node {node}: apps {x} {span[x]} and "
                                     f"{y} {span[y]} overlap in time")
        c.check(f"B3 beta={beta:g}: no core held by two applications at once",
                not clash, "\n".join(clash))
        # B4: running apps pinned
        moved = []
        for a in led["apps"]:
            want = r["P"].get(a["id"])
            if want is not None:
                got = {tn["task"]: tn["node"] for tn in a["task_nodes"]}
                if got != want:
                    moved.append(f"app {a['id']}")
        c.check(f"B4 beta={beta:g}: running applications keep their cores",
                not moved, ", ".join(moved))

    if args.baseline_mapper:
        base, _ = run(args.baseline_mapper, args.graph, resume, [])
        c.check("B1 beta = 0 reproduces the previous algorithm exactly",
                base == outputs[0.0][0] if 0.0 in outputs else False)

    if all(placed == 0 for _, placed, _, _, _ in rows):
        c.check("B2 the synthetic epoch places at least one application", False,
                "no application was placed at any beta - check that --ledger "
                "belongs to --graph")
        return c.done()
    heats = [h for _, placed, _, h, _ in rows]
    monotone = all(b <= a + 1e-9 for a, b in zip(heats, heats[1:]))
    c.effect("B2 mean heat of new placements never rises as beta rises",
            monotone, " -> ".join(f"{h:.3f}" for h in heats))
    c.effect("B2 largest beta lands on cooler tiles than beta = 0",
            heats[-1] < heats[0] - 1e-9,
            f"beta=0: {heats[0]:.3f}, beta={betas[-1]:g}: {heats[-1]:.3f}")

    c.info("")
    c.info(f"{'beta':>6} {'placed':>7} {'deferred':>9} {'mean heat':>10} "
           f"{'comm-weighted hops':>19}")
    for beta, placed, deferred, h, wd in rows:
        c.info(f"{beta:>6g} {placed:>7} {deferred:>9} {h:>10.3f} {wd:>19.2f}")
    c.info("(hot quadrant = heat 1.0, rest 0.05; lower heat is better, "
           "higher hops is the price)")

    if args.run_beta0 and args.run_beta:
        h0, n0 = placement_heat(args.run_beta0)
        hb, nb = placement_heat(args.run_beta)
        c.info("")
        c.info(f"whole run: mean heat at placement  beta=0: {h0:.3f} ({n0} tiles)"
               f"   beta>0: {hb:.3f} ({nb} tiles)")
        c.effect("B5 over a whole run, beta > 0 places onto cooler tiles",
                n0 > 0 and nb > 0 and hb < h0,
                "no placements with heat recorded - does the run have pending "
                "applications after epoch 1 and router data in its states?")
        for label, run_dir in (("beta=0", args.run_beta0), ("beta>0", args.run_beta)):
            sm = summary(run_dir)
            if sm:
                c.check(f"B6 {label}: volume still matches static "
                        f"({sm['volume_error_pct']:+.2f}%), {sm['outcome']}",
                        abs(sm["volume_error_pct"]) <= 0.5
                        and sm["outcome"] == "workload_complete")
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
