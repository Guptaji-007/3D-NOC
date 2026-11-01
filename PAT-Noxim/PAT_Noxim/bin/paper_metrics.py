#!/usr/bin/env python3
"""Metrics from the two reference papers that Noxim's report does not give.

    python3 paper_metrics.py --initial task_ledger.json [--epochs epoch_traffic/]
                             [--arrivals arrivals.json] [--json out.json]
    python3 paper_metrics.py --report <mapper>_report_values.txt
                             [--table traffic.txt --apps traffic.apps]
                             [--arrivals arrivals.txt] [--json out.json]

The second form is for the baseline mappers (Onruntime, Hybrid DPSO), which
write no ledger: TSV edges, node layer and mapping time are taken from the
report they print, which uses the same definitions as PAIR's. Waiting time
needs per-application start times: with --table and --apps (the application
id of each table row, line for line, which both baselines write as
mapping/test_traffic_apps.txt) an application's start is its first row's
window_on.

PAIR paper (same definitions as pair_algorithm/new.cpp's report):
  edges_on_tsv    fraction of all application edges whose two tasks are on
                  vertically adjacent cores (node ids differ by one layer,
                  Gw*Gl), i.e. that use exactly one TSV hop
  avg_node_layer  average layer (z) of every placed task

Li et al., TPDS 2019:
  wait_mean / wait_max  waiting time of an application = cycle it actually
                  started - its arrival. Arrivals default to cycle 0 (every
                  application queued at the start, as in graph3 and the
                  multimedia mix); --arrivals gives them: the file of
                  applications/make_arrivals.py ("<app id> <cycle>" lines)
                  or JSON {app id: cycle}.
  apps_started    applications that started at all
  early_starts    applications that started BEFORE they arrived (must be 0;
                  checked by the audit)

Mapping overhead (both papers):
  mapper_seconds  time spent inside the mapping algorithm over the whole run,
                  summed from the per-epoch values the generator records

Each application's placement and actual start come from the ledger of the
table that first made it inject: the initial ledger covers cycles
[0, first boundary); ledger_epoch_k covers [boundary_k, boundary_k+1). An
application listed in a table whose window opens after that table was
replaced never injected from it (e.g. re-planned just in time), so that
entry is skipped. A run without per-epoch ledgers (the static plan, or the
previous algorithm, which never moves an application) uses the initial
ledger alone.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def app_entries(ledger: dict) -> dict[int, dict]:
    out = {}
    for a in ledger.get("apps", []):
        if not a.get("edges") and not a.get("task_nodes"):
            continue
        ons = [int(e["window_on"]) for e in a.get("edges", [])]
        out[int(a["id"])] = {"start": min(ons) if ons else None,
                             "nodes": [int(t["node"]) for t in a.get("task_nodes", [])],
                             "edges": [(int(e["src_node"]), int(e["dst_node"]))
                                       for e in a.get("edges", [])]}
    return out


def read_arrivals(path: Path | None) -> dict[int, int]:
    if not path or not path.is_file():
        return {}
    text = path.read_text()
    try:
        return {int(k): int(v) for k, v in json.loads(text).items()}
    except ValueError:
        out = {}
        for line in text.splitlines():
            f = line.split()
            if len(f) >= 2 and not line.startswith("#"):
                out[int(f[0])] = int(f[1])
        return out


def wait_stats(starts: dict[int, int], arrivals: dict[int, int]) -> dict:
    waits = [max(0, s - arrivals.get(app, 0)) for app, s in starts.items()]
    return {"wait_mean": sum(waits) / len(waits) if waits else None,
            "wait_max": max(waits) if waits else None,
            "early_starts": sum(1 for app, s in starts.items() if s < arrivals.get(app, 0))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--initial", type=Path)
    ap.add_argument("--report", type=Path,
                    help="a mapper's *_report_values.txt (baseline mappers)")
    ap.add_argument("--table", type=Path, help="with --report: the plan's traffic table")
    ap.add_argument("--apps", type=Path, help="with --report: app id of each table row")
    ap.add_argument("--epochs", type=Path)
    ap.add_argument("--arrivals", type=Path)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()

    if args.report:
        text = args.report.read_text(errors="replace")
        grab = lambda pat: (float(m.group(1)) if (m := re.search(pat, text)) else None)
        out = {"edges_on_tsv": grab(r"Avg Edges on tsv:\s*([\d.eE+-]+)"),
               "avg_node_layer": grab(r"Avg node layer:\s*([\d.eE+-]+)"),
               "wait_mean": None, "wait_max": None,
               "mapper_seconds": grab(r"Running time:\s*([\d.eE+-]+)")}
        if args.table and args.apps and args.table.is_file() and args.apps.is_file():
            rows = [l.split() for l in args.table.read_text().splitlines()
                    if l.strip() and not l.startswith("%")]
            ids = [int(l) for l in args.apps.read_text().split()]
            if len(rows) != len(ids):
                raise SystemExit(f"{args.apps}: {len(ids)} ids for {len(rows)} rows of {args.table}")
            starts: dict[int, int] = {}
            for r, app in zip(rows, ids):
                starts[app] = min(starts.get(app, int(r[4])), int(r[4]))
            out.update(wait_stats(starts, read_arrivals(args.arrivals)))
            out["apps_started"] = len(starts)
        if args.json:
            args.json.write_text(json.dumps(out, indent=2))
        for k, v in out.items():
            print(f"{k:16}{v}")
        return 0
    if not args.initial:
        ap.error("--initial (or --report) is required")
    initial = json.loads(args.initial.read_text())
    mesh = initial["mesh"]
    layer_size = int(mesh["gw"]) * int(mesh["gl"])

    # (live from, live until, ledger): the initial table, then one per epoch
    tables = []
    ledgers = {}
    arming = []
    if args.epochs and args.epochs.is_dir():
        for p in args.epochs.glob("ledger_epoch_*.json"):
            ledgers[int(re.search(r"(\d+)\.json$", p.name).group(1))] = p
        log = args.epochs / "arming_log.jsonl"
        if log.is_file():
            arming = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    starts = {int(r["epoch"]): int(r["start"]) for r in arming if "start" in r}
    boundaries = sorted(starts)
    first_boundary = starts[boundaries[0]] if boundaries else float("inf")
    tables.append((0, first_boundary, initial))
    for i, k in enumerate(boundaries):
        if k in ledgers:
            until = starts[boundaries[i + 1]] if i + 1 < len(boundaries) else float("inf")
            tables.append((starts[k], until, json.loads(ledgers[k].read_text())))

    placed: dict[int, dict] = {}
    for live_from, live_until, ledger in tables:
        for app, e in app_entries(ledger).items():
            if app in placed or e["start"] is None:
                continue
            # injected from this table only if its window opened while live
            if e["start"] < live_until:
                placed[app] = e

    arrivals = read_arrivals(args.arrivals)

    nodes = [n for e in placed.values() for n in e["nodes"]]
    edges = [x for e in placed.values() for x in e["edges"]]
    tsv = sum(1 for s, d in edges if abs(s - d) == layer_size)
    waits = wait_stats({app: e["start"] for app, e in placed.items()}, arrivals)
    mapper_s = sum(float(r.get("mapper_seconds", 0.0)) for r in arming)

    out = {
        "edges_on_tsv": tsv / len(edges) if edges else None,
        "avg_node_layer": sum(n // layer_size for n in nodes) / len(nodes) if nodes else None,
        **waits,
        "apps_started": len(placed),
        "apps_total": len(app_entries(initial)) if not ledgers else
                      len({a for _, _, l in tables for a in app_entries(l)}),
        "mapper_seconds": mapper_s if arming else None,
    }
    if args.json:
        args.json.write_text(json.dumps(out, indent=2))
    for k, v in out.items():
        print(f"{k:16}{v:.4g}" if isinstance(v, float) else f"{k:16}{v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
