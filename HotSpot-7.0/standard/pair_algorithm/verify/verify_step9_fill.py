#!/usr/bin/env python3
"""STEP 9 - fill instead of defer (MAPPER_FILL / --fill).

    python3 verify/verify_step9_fill.py --mapper ./new_program \\
        --graph <graph.xml> --baseline-dir <static_baseline dir> \\
        --generator <generate_epoch_traffic.py> --epoch 50 --out <dir> \\
        [--env MAPPER_JIT=1 --env MAPPER_BETA=1 ...]

Runs the epoch harness twice with the same settings, fill off and fill on,
then checks the fill-on run epoch by epoch:

  F1 fill changes nothing until it rescues an application: on every epoch's
     input, an epoch with no rescue is byte-identical with fill off, and in an
     epoch with a rescue every app placed before it lands on the same cores
  F2 no application waits while the chip has room: every remaining deferral
     needs more bricks than the whole chip has free
  F3 no core double-booked, no running application moved
  F4 rescued applications respect the hot-tile gate (when one is set)
  F5 no rescued application is placed before its turn
  F6 the run conserves volume exactly and completes every application

and reports, fill off vs on (effects, never failures): deferrals, cycles
applications waited beyond their scheduled start, ideal-network makespan.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vcommon import (Checker, arming_log, durable, epoch_dir, ledgers,  # noqa
                     placement_problems, read_resume, resumes, run_mapper,
                     summary)

# generator-side settings are already baked into the resume file's H lines
FLAG = {"MAPPER_JIT": lambda v: ["--jit"] if v != "0" else [],
        "MAPPER_ALPHA": lambda v: ["--alpha", v],
        "MAPPER_BETA": lambda v: ["--beta", v],
        "MAPPER_GAMMA": lambda v: ["--gamma", v],
        "MAPPER_HEAT_GATE": lambda v: ["--heat-gate", v]}
DEFER = re.compile(r"Deferred Application (\d+) \(no free region; need (\d+) pairs, free([^)]*)\)")
EVENT = re.compile(r"(Resume-mapped|Fill-placed|Deferred) Application (\d+)")


def harness(args, name: str, extra_env: list[str]) -> Path:
    out = args.out / name
    cmd = [sys.executable, str(Path(__file__).parent / "epoch_harness.py"),
           "--graph", str(args.graph), "--baseline-dir", str(args.baseline_dir),
           "--mapper", str(args.mapper), "--generator", str(args.generator),
           "--epoch", str(args.epoch), "--out", str(out)]
    for kv in args.env + extra_env:
        cmd += ["--env", kv]
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(f"  {r.stdout.strip()}")
    if r.returncode != 0:
        raise SystemExit(f"harness run '{name}' failed:\n{r.stderr[-2000:]}")
    return out


def waits(run: Path) -> tuple[int, int]:
    """(deferrals, cycles applications waited beyond their scheduled start)"""
    d = epoch_dir(run)
    origin = {int(k): v for k, v in durable(d).get("origin", {}).items()}
    placed_at, deferrals = {}, 0
    for rec in arming_log(d):
        deferrals += len(rec.get("deferred", []))
        for a in rec.get("placed", []):
            placed_at.setdefault(a, rec["start"])
    late = sum(max(0, placed_at[a] - origin[a]) for a in placed_at if a in origin)
    return deferrals, late


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapper", type=Path, required=True)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--baseline-dir", type=Path, required=True)
    ap.add_argument("--generator", type=Path, required=True)
    ap.add_argument("--epoch", type=int, default=50)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--env", action="append", default=[])
    args = ap.parse_args()

    c = Checker("STEP 9: fill instead of defer")
    settings = dict(kv.partition("=")[::2] for kv in args.env)
    flags = [f for k, v in settings.items() if k in FLAG for f in FLAG[k](v)]
    gate = float(settings.get("MAPPER_HEAT_GATE", "0") or 0)
    c.info(f"settings: {' '.join(args.env) or '(defaults)'}, epoch {args.epoch}")

    off = harness(args, "fill_off", [])
    on = harness(args, "fill_on", ["MAPPER_FILL=1"])
    d = epoch_dir(on)

    rescues = identical = prefix_apps = 0
    f1, f2, f3, f4, f5 = [], [], [], [], []
    starts = {rec["epoch"]: (rec["start"], rec["end"]) for rec in arming_log(d)
              if "start" in rec}
    led_of = ledgers(d)
    for n, res in resumes(d).items():
        if n not in starts:
            continue
        start, end = starts[n]
        r = read_resume(res)
        t_off, l_off, o_off = run_mapper(args.mapper, args.graph, res, flags,
                                         start, end - start, n)
        t_on, l_on, o_on = run_mapper(args.mapper, args.graph, res, flags + ["--fill"],
                                      start, end - start, n)
        events = EVENT.findall(o_on)
        rescued = [int(a) for kind, a in events if kind == "Fill-placed"]

        # F1
        if not rescued:
            identical += 1
            if t_on != t_off:
                f1.append(f"epoch {n}: no rescue, but the table differs from fill off")
        else:
            rescues += len(rescued)
            before = []
            for kind, a in events:
                if kind == "Fill-placed":
                    break
                if kind == "Resume-mapped":
                    before.append(int(a))
            nodes = lambda led: {a["id"]: {tn["task"]: tn["node"] for tn in a["task_nodes"]}
                                 for a in led["apps"]}
            n_off, n_on = nodes(l_off), nodes(l_on)
            for a in before:
                prefix_apps += 1
                if n_off.get(a) != n_on.get(a):
                    f1.append(f"epoch {n}: app {a}, placed before the first rescue, moved")

        # F2-F5 on the run's own record of this epoch
        log = (d / f"mapper_epoch_{n:03d}.log")
        text = log.read_text() if log.is_file() else ""
        for app, need, free in DEFER.findall(text):
            total = sum(int(v) for v in re.findall(r"=(\d+)", free))
            if total >= int(need):
                f2.append(f"epoch {n}: app {app} waited needing {need} pairs "
                          f"with {total} free")
        if n in led_of:
            led = json.loads(led_of[n].read_text())
            f3 += [f"epoch {n}: {p}" for p in placement_problems(led, r["P"])]
            run_rescued = [int(a) for a in re.findall(r"Fill-placed Application (\d+)", text)]
            for a in led["apps"]:
                if a["id"] not in run_rescued:
                    continue
                hot = [tn["node"] for tn in a["task_nodes"]
                       if gate > 0 and r["H"].get(tn["node"], 0.0) >= gate]
                if hot:
                    f4.append(f"epoch {n}: rescued app {a['id']} on gated nodes {hot[:5]}")
                origin = r["S"].get(a["id"], {}).get("origin", -1)
                if settings.get("MAPPER_JIT", "0") != "0" and origin >= end:
                    f5.append(f"epoch {n}: rescued app {a['id']} starts at {origin}, "
                              f"after this epoch ends ({end})")

    c.check(f"F1 fill changes nothing until it rescues an app "
            f"({identical} epochs identical, {prefix_apps} earlier placements unchanged)",
            not f1, "\n".join(f1))
    c.check("F2 no application waits while the chip has enough free bricks",
            not f2, "\n".join(f2))
    c.check("F3 no core double-booked, no running application moved",
            not f3, "\n".join(f3))
    if gate > 0:
        c.check(f"F4 rescued applications avoid tiles at heat >= {gate:g}",
                not f4, "\n".join(f4))
    c.check("F5 no rescued application is placed before its turn", not f5, "\n".join(f5))
    s = summary(on)
    nd, napps = len(s.get("done", [])), len(s.get("runtime", {}))
    c.check(f"F6 volume conserved ({s.get('volume_error_pct', 99):+.2e}%) and "
            f"all {napps} applications completed",
            s.get("outcome") == "workload_complete"
            and abs(s.get("volume_error_pct", 99)) < 1e-6 and nd == napps > 0)
    if rescues == 0:
        c.info("F1 NOT EXERCISED: fill rescued nothing on this workload")

    d_off, w_off = waits(off)
    d_on, w_on = waits(on)
    m_off, m_on = summary(off).get("finish_cycle", 0), s.get("finish_cycle", 0)
    c.effect("E1 fewer deferrals", d_on < d_off, f"{d_off} -> {d_on}")
    c.effect("E2 applications wait less past their scheduled start",
             w_on < w_off, f"{w_off} -> {w_on} cycles")
    c.effect("E3 ideal-network makespan not longer", m_on <= m_off, f"{m_off} -> {m_on}")
    c.info("")
    c.info(f"{'':<28}{'fill off':>10}{'fill on':>10}")
    c.info(f"{'deferrals':<28}{d_off:>10}{d_on:>10}")
    c.info(f"{'fill rescues':<28}{0:>10}{sum(s.get('filled_per_epoch', {}).values()):>10}")
    c.info(f"{'cycles waited past start':<28}{w_off:>10}{w_on:>10}")
    c.info(f"{'makespan (ideal network)':<28}{m_off:>10}{m_on:>10}")
    return c.done()


if __name__ == "__main__":
    raise SystemExit(main())
