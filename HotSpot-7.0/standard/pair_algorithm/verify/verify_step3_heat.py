#!/usr/bin/env python3
"""STEP 3 - measured heat reaches the mapper intact, and changes nothing at beta = 0.

    python3 verify/verify_step3_heat.py <run> --mapper ./new_program --graph <graph.xml>

<run> is a step-3 run (harness or Noxim) whose state files carry the per-router
section. Checks the whole chain Noxim -> generator -> resume file -> mapper:

  H1 the generator's H values are exactly the smoothed, normalised epoch
     deltas of the router counters (recomputed here independently)
  H2 every H value is in [0,1] and the hottest tile is exactly 1
  H3 the mapper loads every H value exactly (--dump-heat)
  H4 at beta = 0, heat present vs heat stripped gives byte-identical output
  H5 at beta > 0, heat does change the output (the term is wired in)
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import Checker, arming_log, epoch_dir, read_resume, resumes, states  # noqa


def recompute(state_files: dict[int, Path], smoothing: float) -> dict[int, dict[int, float]]:
    """Independent re-implementation: epoch -> normalised heat."""
    out, ema, prev = {}, {}, None
    for n, p in state_files.items():
        routers = json.loads(p.read_text()).get("routers")
        if not routers:
            continue
        now = {int(r["node"]): float(r["router_dyn"]) + float(r["core_dyn"])
               for r in routers}
        new = {}
        for node, v in now.items():
            delta = max(0.0, v - (prev or {}).get(node, 0.0))
            new[node] = smoothing * delta + (1 - smoothing) * ema.get(node, delta)
        ema, prev = new, now
        top = max(ema.values(), default=0.0)
        out[n] = {k: (v / top if top > 0 else 0.0) for k, v in ema.items()}
    return out


EPOCH_ARGS = ["--start", "100", "--epoch", "100", "--epoch-index", "1"]


def run_mapper(mapper: Path, graph: Path, resume: Path, extra: list[str],
               workdir: Path) -> tuple[bytes, bytes]:
    cmd = [str(mapper.resolve()), str(graph.resolve()), "--resume", str(resume.resolve()),
           *EPOCH_ARGS, *extra]
    env = {k: v for k, v in __import__("os").environ.items()
           if not k.startswith("MAPPER_")}
    subprocess.run(cmd, cwd=mapper.resolve().parent, env=env,
                   capture_output=True, check=True)
    m = mapper.resolve().parent / "mapping"
    return (m / "test_traffic.txt").read_bytes(), (m / "task_ledger.json").read_bytes()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--mapper", type=Path, required=True)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--smoothing", type=float, default=0.5)
    ap.add_argument("--beta", type=float, default=5.0,
                    help="beta used for the non-vacuity check H5")
    args = ap.parse_args()

    d = epoch_dir(args.run)
    c = Checker("STEP 3: measured heat")
    res = {n: read_resume(p) for n, p in resumes(d).items()}
    st = states(d)
    if not any(json.loads(p.read_text()).get("routers") for p in st.values()):
        c.check("state files carry a per-router section", False,
                "rebuild Noxim with the NoximNoC.cpp change (routers in "
                "runtime_state); an older binary exports no heat")
        return c.done()

    expected = recompute(st, args.smoothing)
    worst, checked = 0.0, 0
    for n, r in res.items():
        if n not in expected or not r["H"]:
            continue
        for node, h in r["H"].items():
            worst = max(worst, abs(h - expected[n].get(node, 0.0)))
            checked += 1
    c.check(f"H1 H lines equal an independent recomputation "
            f"({checked} values, max error {worst:.2e})",
            checked > 0 and worst <= 1e-5)

    bad = [f"epoch {n}: max {max(r['H'].values()):.6f}, min {min(r['H'].values()):.6f}"
           for n, r in res.items() if r["H"] and
           (min(r["H"].values()) < 0 or max(r["H"].values()) > 1
            or abs(max(r["H"].values()) - 1.0) > 1e-6)]
    c.check("H2 heat is normalised: all in [0,1], hottest tile exactly 1",
            not bad, "\n".join(bad))

    # Use the epoch in which the mapper actually placed the most applications:
    # an epoch where everything pending is deferred or waiting cannot show
    # the heat term doing anything, whatever beta is.
    log = arming_log(d)
    jit = any(r.get("waiting") for r in log)
    placed = {r["epoch"]: len(r.get("placed", [])) for r in log}
    candidates = sorted((cnt, n) for n, cnt in placed.items()
                        if cnt > 0 and n in res and res[n]["H"])
    if not candidates:
        c.info("no epoch placed an application with heat recorded; H3-H5 "
               "need one (run with more epochs or a busier workload)")
        return c.done()
    count, n = candidates[-1]
    resume = resumes(d)[n]
    extra_jit = ["--jit"] if jit else []
    rec = next(r for r in log if r["epoch"] == n)
    # invoke the mapper exactly as the generator did for that epoch
    EPOCH_ARGS[:] = ["--start", str(rec["start"]),
                     "--epoch", str(rec["end"] - rec["start"]),
                     "--epoch-index", str(n)]
    c.info(f"mapper checks use {resume.name} ({count} applications placed"
           f"{', JIT' if jit else ''})")

    tmp = Path(tempfile.mkdtemp())
    dump = tmp / "heat_dump.txt"
    run_mapper(args.mapper, args.graph, resume, ["--dump-heat", str(dump)] + extra_jit, tmp)
    loaded = {int(a): float(b) for a, b in
              (l.split() for l in dump.read_text().splitlines())}
    err = max((abs(loaded.get(node, 0.0) - h) for node, h in res[n]["H"].items()),
              default=1.0)
    c.check(f"H3 mapper loaded every H value exactly (max error {err:.2e})",
            err <= 1e-5)

    stripped = tmp / "resume_no_heat.txt"
    stripped.write_text("\n".join(l for l in resume.read_text().splitlines()
                                  if not l.startswith("H ")) + "\n")
    with_heat = run_mapper(args.mapper, args.graph, resume, extra_jit, tmp)
    without = run_mapper(args.mapper, args.graph, stripped, extra_jit, tmp)
    c.check("H4 beta = 0: heat present vs stripped gives identical output",
            with_heat == without)

    hot = run_mapper(args.mapper, args.graph, resume,
                     ["--beta", str(args.beta)] + extra_jit, tmp)
    c.check(f"H5 beta = {args.beta}: heat changes the placement (term is wired in)",
            hot[0] != without[0],
            "identical output - either no pending app fit anywhere else, or "
            "the heat term is not reaching find_compact_mapping")
    shutil.rmtree(tmp, ignore_errors=True)
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
