#!/usr/bin/env python3
"""Drive the epoch loop (generator + resume mapper) WITHOUT Noxim.

    python3 verify/epoch_harness.py \\
        --graph ../applications/graph.xml \\
        --baseline-dir verify_out/step0/graph/static_baseline \\
        --mapper ./new_program \\
        --generator ../../../PAT-Noxim/PAT_Noxim/bin/generate_epoch_traffic.py \\
        --epoch 100 --out verify_out/harness/new [--env MAPPER_JIT=1]

Noxim is replaced by an IDEAL network: during each epoch every row of the
live table delivers exactly pir x (cycles its window overlaps the epoch)
packets, instantly. That makes the run deterministic and noise-free, which is
what an algorithm-to-algorithm comparison needs: any difference between two
harness runs is caused by the mapper/generator, not by random injection.

The harness also accounts for the whole run the way the static table would:
total packets injected (should equal the static table's volume), per-app armed
cycles (should equal each app's runtime), placement events per epoch, and the
offered-load profile over time.

It writes runtime_state_epoch_NNN.json files in the same format Noxim does,
including a per-router section of cumulative activity, so the heat-aware steps
can be exercised too. --hotspot marks a region whose tiles additionally burn
a large constant activity every epoch, standing in for a thermal hot spot.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def read_table(path: Path) -> list[tuple]:
    rows = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if line and not line.startswith("%"):
            f = line.split()
            if len(f) < 6:
                raise SystemExit(f"{path}:{n}: not a traffic-table row "
                                 f"(need 6 fields: src dst pir por on off): {line!r}")
            rows.append((int(f[0]), int(f[1]), float(f[2]), int(f[4]), int(f[5])))
    return rows


def overlap(on: int, off: int, t0: int, t1: int) -> int:
    return max(0, min(off, t1) - max(on, t0))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--graph", required=True, type=Path)
    ap.add_argument("--baseline-dir", required=True, type=Path,
                    help="dir holding the static mapper's test_traffic.txt and "
                         "task_ledger.json - the table live before epoch 1")
    ap.add_argument("--mapper", required=True, type=Path)
    ap.add_argument("--generator", required=True, type=Path)
    ap.add_argument("--epoch", type=int, default=100)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--env", action="append", default=[],
                    help="KEY=VALUE passed to the generator (and so the mapper)")
    ap.add_argument("--max-epochs", type=int, default=0,
                    help="safety stop; default 4x the static horizon")
    ap.add_argument("--hotspot", default="",
                    help="x0,x1,y0,y1: tiles in this box get extra activity")
    ap.add_argument("--temp", default="",
                    help="base,span: write a STAND-IN temperature per tile, "
                         "base + span * (epoch activity / busiest tile's), so "
                         "the temperature-driven mapper options can be "
                         "exercised without Noxim's thermal model")
    args = ap.parse_args()

    # Clear the output FIRST: if anything below fails, no earlier run's results
    # may be left behind for a verifier to read and "pass".
    shutil.rmtree(args.out, ignore_errors=True)

    base_table = read_table(args.baseline_dir / "test_traffic.txt")
    base_ledger = json.loads((args.baseline_dir / "task_ledger.json").read_text())
    mesh = base_ledger["mesh"]
    gw, gl = mesh["gw"], mesh["gl"]
    total_nodes = mesh["total_nodes"]
    horizon = max(off for *_, off in base_table)
    max_epochs = args.max_epochs or (4 * horizon // args.epoch + 4)

    hot = None
    if args.hotspot:
        x0, x1, y0, y1 = (int(v) for v in args.hotspot.split(","))
        hot = {n for n in range(total_nodes)
               if x0 <= n % gw <= x1 and y0 <= (n // gw) % gl <= y1}

    shutil.rmtree(args.out, ignore_errors=True)
    epoch_dir = args.out / "epoch_traffic"
    epoch_dir.mkdir(parents=True)
    ledger_path = args.out / "task_ledger.json"
    shutil.copy(args.baseline_dir / "task_ledger.json", ledger_path)

    env = dict(os.environ)
    for kv in [k for k in env if k.startswith("MAPPER_")]:
        env.pop(kv, None)
    for kv in args.env:
        key, _, value = kv.partition("=")
        env[key] = value

    live = base_table
    received = defaultdict(float)      # (src,dst) -> cumulative packets
    activity = defaultdict(float)      # node -> cumulative activity
    injected_total = 0.0
    load_profile: list[float] = []
    epochs = []
    outcome = "max_epochs"

    def simulate(t0: int, t1: int):
        nonlocal injected_total
        for c in range(t0, t1):
            load_profile.append(sum(pir for _, _, pir, on, off in live
                                    if on <= c < off))
        for src, dst, pir, on, off in live:
            pk = pir * overlap(on, off, t0, t1)
            received[(src, dst)] += pk
            activity[src] += pk
            activity[dst] += pk
            injected_total += pk
        if hot:
            for n in hot:
                activity[n] += 50.0 * (t1 - t0) / 100.0

    t_base, t_span = ((float(v) for v in args.temp.split(","))
                      if args.temp else (0.0, 0.0))
    previous = defaultdict(float)
    for k in range(1, max_epochs + 1):
        t0, t1 = (k - 1) * args.epoch, k * args.epoch
        simulate(t0, t1)
        delta = {n: activity[n] - previous[n] for n in range(total_nodes)}
        previous = defaultdict(float, activity)
        busiest = max(delta.values()) or 1.0

        state = {
            "epoch": k, "cycle": t1,
            "flows": [{"src": s, "dst": d, "pir": pir, "window_on": on,
                       "window_off": off,
                       "received_packets": int(received[(s, d)]),
                       "received_flits": int(received[(s, d)]) * 8,
                       "last_flit_cycle": t1}
                      for s, d, pir, on, off in live],
            # cumulative, like Noxim's counters; the generator takes deltas
            "routers": [{"node": n, "router_dyn": activity[n] * 1e-9,
                         "core_dyn": activity[n] * 1e-9,
                         **({"temp_c": t_base + t_span * delta[n] / busiest}
                            if args.temp else {})}
                        for n in range(total_nodes)],
        }
        state_path = epoch_dir / f"runtime_state_epoch_{k:03d}.json"
        state_path.write_text(json.dumps(state))

        out_table = epoch_dir / f"traffic_epoch_{k:03d}.txt"
        cmd = [sys.executable, str(args.generator),
               "--ledger", str(ledger_path), "--state", str(state_path),
               "--output", str(out_table), "--epoch-cycles", str(args.epoch),
               "--mapper", str(args.mapper), "--graph", str(args.graph),
               "--epoch-index", str(k)]
        r = subprocess.run(cmd, env=env, capture_output=True, text=True)
        epochs.append({"epoch": k, "cycle": t1, "rc": r.returncode,
                       "stderr": r.stderr.strip()[-300:]})
        if r.returncode == 0:
            live = read_table(out_table)
        elif r.returncode == 2:
            outcome = "workload_complete"
            break
        # rc 1: generation failed, the previous table stays live (as in Noxim)

    # drain: the live table keeps injecting until its windows close
    t = len(epochs) * args.epoch
    tail = max([off for *_, off in live] + [t])
    if tail > t:
        simulate(t, tail)

    static_volume = sum(pir * (off - on) for _, _, pir, on, off in base_table)
    done_state = json.loads((epoch_dir / "completed_apps.json").read_text()) \
        if (epoch_dir / "completed_apps.json").is_file() else {}
    arming = [json.loads(l) for l in
              (epoch_dir / "arming_log.jsonl").read_text().splitlines()] \
        if (epoch_dir / "arming_log.jsonl").is_file() else []

    summary = {
        "outcome": outcome,
        "epochs": len(epochs),
        "failures": sum(1 for e in epochs if e["rc"] == 1),
        "static_volume": static_volume,
        "injected_volume": injected_total,
        "volume_error_pct": (injected_total - static_volume) / static_volume * 100
                            if static_volume else 0.0,
        "peak_offered_load": max(load_profile) if load_profile else 0.0,
        "active_cycles": sum(1 for x in load_profile if x > 0),
        # ideal-network makespan: the cycle after the last one with any load
        "finish_cycle": max((c + 1 for c, x in enumerate(load_profile) if x > 0),
                            default=0),
        "armed": done_state.get("armed", {}),
        "runtime": done_state.get("runtime", {}),
        "done": done_state.get("done", []),
        "placed_per_epoch": {a["epoch"]: len(a.get("placed", [])) for a in arming},
        "deferred_per_epoch": {a["epoch"]: len(a.get("deferred", [])) for a in arming},
        "waiting_per_epoch": {a["epoch"]: len(a.get("waiting", [])) for a in arming},
        "filled_per_epoch": {a["epoch"]: len(a.get("filled", [])) for a in arming},
        "epoch_log": epochs,
    }
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(f"{args.out}: {outcome} after {len(epochs)} epochs, "
          f"{summary['failures']} failures, volume {injected_total:.1f} vs "
          f"static {static_volume:.1f} ({summary['volume_error_pct']:+.2f}%), "
          f"peak load {summary['peak_offered_load']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
