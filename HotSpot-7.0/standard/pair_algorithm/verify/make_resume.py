#!/usr/bin/env python3
"""Build a synthetic resume file from a mapper ledger, for testing the
mapper's --resume path without running Noxim.

    python3 verify/make_resume.py mapping/task_ledger.json out.txt [--heat]

Each application's status follows its real schedule window at the resume
cycle (--start): finished before it -> done, not yet started -> pending,
spanning it -> running (every other one is declared pending instead, so the
re-placement path is exercised even on workloads where everything starts at
cycle 0). Using the real windows matters: a time-multiplexed schedule gives
the same cores to applications that run at different times, and marking two
of those "running" together would describe an impossible chip.
--heat also writes H lines with a synthetic hot spot.
"""
import argparse
import json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("out")
    ap.add_argument("--heat", action="store_true",
                    help="add H lines: one hot corner of the mesh")
    ap.add_argument("--start", type=int, default=100,
                    help="resume cycle the statuses are taken at")
    ap.add_argument("--congestion", action="store_true",
                    help="add C lines: the left half of the mesh congested - "
                         "where the compact search naturally places first, so "
                         "the congestion term has something to steer away from")
    ap.add_argument("--hot-block", action="store_true",
                    help="H lines with one small hot block (2x2 on every layer) "
                         "in the middle of the mesh, everything else cold - for "
                         "the neighbourhood test")
    args = ap.parse_args()

    ledger = json.load(open(args.ledger))
    mesh = ledger["mesh"]
    gw, gl, total = mesh["gw"], mesh["gl"], mesh["total_nodes"]
    apps = sorted(ledger["apps"], key=lambda a: a["id"])

    with open(args.out, "w") as out:
        out.write("# synthetic resume file for verification\n")
        status_of = {}
        for i, app in enumerate(apps):
            on = min((e["window_on"] for e in app["edges"]), default=0)
            off = max((e["window_off"] for e in app["edges"]), default=0)
            if off <= args.start:
                status = "done"
            elif on > args.start:
                status = "pending"
            else:
                status = "running" if i % 2 == 0 else "pending"
            status_of[app["id"]] = status
            out.write(f"S {app['id']} {status} 0 {app['runtime']} {on}\n")
        for app in apps:
            if status_of[app["id"]] != "running":
                continue
            for tn in app.get("task_nodes", []):
                out.write(f"P {app['id']} {tn['task']} {tn['node']}\n")
        if args.congestion:
            for node in range(total):
                x = node % gw
                out.write(f"C {node} {1.0 if x < gw // 2 else 0.05}\n")
        if args.hot_block:
            cx, cy = gw // 2, gl // 2
            for node in range(total):
                x, y = node % gw, (node // gw) % gl
                hot = cx - 1 <= x <= cx and cy - 1 <= y <= cy
                out.write(f"H {node} {1.0 if hot else 0.0}\n")
        if args.heat:
            # hot where x < gw/2 and y < gl/2, on every layer
            for node in range(total):
                x = node % gw
                y = (node // gw) % gl
                heat = 1.0 if (x < gw // 2 and y < gl // 2) else 0.05
                out.write(f"H {node} {heat}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
