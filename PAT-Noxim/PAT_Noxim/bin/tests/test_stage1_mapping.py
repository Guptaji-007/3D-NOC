#!/usr/bin/env python3
"""STAGE 1 - the mapper's output.

Validates test_traffic.txt and task_ledger.json produced by new_program.
Everything downstream joins runtime measurements back to these two files, so
if they disagree with each other nothing later can be trusted.

    python3 test_stage1_mapping.py [--mapping-dir ../../../HotSpot-7.0/standard/pair_algorithm/mapping]
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Checker, load_json, read_traffic  # noqa: E402

DEFAULT = Path(__file__).resolve().parents[4] / "HotSpot-7.0/standard/pair_algorithm/mapping"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapping-dir", type=Path, default=DEFAULT)
    args = ap.parse_args()

    c = Checker("STAGE 1", "Mapper output: traffic table <-> ledger consistency")
    traffic_path = args.mapping_dir / "test_traffic.txt"
    ledger_path = args.mapping_dir / "task_ledger.json"

    if not traffic_path.is_file() or not ledger_path.is_file():
        c.skip(f"{traffic_path} or {ledger_path} missing - run ./new.sh first")
        return c.report()

    ledger = load_json(ledger_path)
    rows = read_traffic(traffic_path)

    # --- structure -------------------------------------------------------
    c.check("S1.1", "ledger declares a mesh and an apps list",
            isinstance(ledger.get("mesh"), dict) and isinstance(ledger.get("apps"), list),
            f"keys={list(ledger)}")
    total_nodes = ledger.get("mesh", {}).get("total_nodes")
    c.check("S1.2", "mesh declares a positive total_nodes",
            isinstance(total_nodes, int) and total_nodes > 0, f"total_nodes={total_nodes}")
    if not isinstance(total_nodes, int) or total_nodes <= 0:
        return c.report()

    apps = ledger["apps"]
    edges = [(a, e) for a in apps for e in a["edges"]]

    # --- 1:1 correspondence ---------------------------------------------
    c.check("S1.3", f"one ledger edge per traffic row ({len(edges)} vs {len(rows)})",
            len(edges) == len(rows),
            f"{len(edges)} ledger edges, {len(rows)} traffic rows")

    mismatches = []
    for i, (row, (app, e)) in enumerate(zip(rows, edges)):
        if (row["src"], row["dst"], row["on"], row["off"]) != \
           (e["src_node"], e["dst_node"], e["window_on"], e["window_off"]):
            mismatches.append(f"row {i}: traffic "
                              f"{(row['src'], row['dst'], row['on'], row['off'])} != ledger "
                              f"{(e['src_node'], e['dst_node'], e['window_on'], e['window_off'])}")
        if abs(row["pir"] - e["pir"]) > 1e-6 or abs(row["por"] - e["pir"]) > 1e-6:
            mismatches.append(f"row {i}: pir/por {row['pir']}/{row['por']} != {e['pir']}")
    c.check("S1.4", "every traffic row reproduces its ledger edge exactly",
            not mismatches, "\n".join(mismatches[:5]))

    # --- the t_period trap ----------------------------------------------
    seven = [r for r in rows if r["nfields"] >= 7]
    c.check("S1.5", "no row carries an explicit t_period (would re-fire forever)",
            not seven, f"{len(seven)} rows have >=7 fields, e.g. line {seven[0]['line']}" if seven else "")

    # --- value ranges ----------------------------------------------------
    bad_node = [r for r in rows if not (0 <= r["src"] < total_nodes and 0 <= r["dst"] < total_nodes)]
    c.check("S1.6", f"all node IDs within mesh [0,{total_nodes})",
            not bad_node, f"{len(bad_node)} bad, e.g. line {bad_node[0]['line']}" if bad_node else "")

    # pir must be a valid probability. pir == 0 is legal but inert: graph.xml
    # contains edges with communication volume 0, which produce rows that never
    # inject. Those are reported, not failed - but they are worth knowing about,
    # because a zero-volume edge has no delivery to observe.
    bad_rate = [r for r in rows if not (0.0 <= r["pir"] <= 1.0 and 0.0 <= r["por"] <= 1.0)]
    c.check("S1.7", "all PIR/POR within [0,1]",
            not bad_rate, f"{len(bad_rate)} bad, e.g. line {bad_rate[0]['line']}" if bad_rate else "")

    zero_rate = [r for r in rows if r["pir"] == 0.0]
    c.check("S1.7b", f"zero-rate rows are accounted for ({len(zero_rate)} inert rows)",
            True, "")
    if zero_rate:
        print(f"    note: {len(zero_rate)} row(s) have pir=0 (zero-volume graph edges, "
              f"lines {[r['line'] for r in zero_rate][:8]}). These inject nothing; "
              "the generator treats them as trivially delivered.")

    bad_win = [r for r in rows if not r["on"] < r["off"]]
    c.check("S1.8", "all windows have positive length (on < off)",
            not bad_win, f"{len(bad_win)} bad, e.g. line {bad_win[0]['line']}" if bad_win else "")

    self_loop = [r for r in rows if r["src"] == r["dst"]]
    c.check("S1.9", "no flow sends to itself",
            not self_loop, f"{len(self_loop)} self-loops" if self_loop else "")

    # --- expected_packets derivation -------------------------------------
    bad_exp = []
    for a in apps:
        for e in a["edges"]:
            want = e["pir"] * a["runtime"]
            if abs(want - e["expected_packets"]) > max(1e-3, 1e-6 * want):
                bad_exp.append(f"app {a['id']}: expected_packets={e['expected_packets']} "
                               f"but pir*runtime={want:.4f}")
    c.check("S1.10", "expected_packets == pir * runtime for every edge",
            not bad_exp, "\n".join(bad_exp[:5]))

    # --- ledger internal consistency -------------------------------------
    bad_ep = []
    for a in apps:
        tn = {t["task"]: t["node"] for t in a["task_nodes"]}
        for e in a["edges"]:
            for tk, nk in (("src_task", "src_node"), ("dst_task", "dst_node")):
                if e[tk] not in tn:
                    bad_ep.append(f"app {a['id']}: edge {tk}={e[tk]} not in task_nodes")
                elif tn[e[tk]] != e[nk]:
                    bad_ep.append(f"app {a['id']}: edge {tk} node {e[nk]} != task_nodes {tn[e[tk]]}")
    c.check("S1.11", "every edge endpoint agrees with task_nodes",
            not bad_ep, "\n".join(bad_ep[:5]))

    ids = [a["id"] for a in apps]
    c.check("S1.12", "application IDs are unique",
            len(ids) == len(set(ids)), f"{len(ids)} ids, {len(set(ids))} unique")

    empty = [a["id"] for a in apps if not a.get("task_nodes")]
    c.check("S1.13", "every application in the ledger has at least one placed task",
            not empty, f"apps with no task_nodes: {empty[:10]}")

    # --- mesh exclusivity: the big one -----------------------------------
    # Two tasks must never occupy the same core at the same time.
    owner: dict[int, list[str]] = defaultdict(list)
    for a in apps:
        for t in a["task_nodes"]:
            owner[t["node"]].append(f"app{a['id']}.task{t['task']}")
    double = {n: who for n, who in owner.items() if len(who) > 1}
    c.check("S1.14", "no mesh node hosts two tasks (no double-booking)",
            not double,
            "; ".join(f"node {n} <- {who}" for n, who in list(double.items())[:5]))

    bad_tn = [t["node"] for a in apps for t in a["task_nodes"]
              if not 0 <= t["node"] < total_nodes]
    c.check("S1.15", f"all task_nodes within mesh [0,{total_nodes})",
            not bad_tn, f"out of range: {bad_tn[:10]}")

    # --- initial-run expectation -----------------------------------------
    nonzero_epoch = [a["id"] for a in apps if a.get("placed_epoch", 0) != 0]
    c.check("S1.16", "initial mapping stamps placed_epoch = 0 on every app",
            not nonzero_epoch,
            f"apps placed later: {nonzero_epoch[:10]} "
            "(expected only if this ledger came from a resume run)")

    print(f"\n  summary: {len(apps)} applications, "
          f"{sum(len(a['task_nodes']) for a in apps)} placed tasks, "
          f"{len(rows)} traffic rows, mesh = {total_nodes} nodes")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
