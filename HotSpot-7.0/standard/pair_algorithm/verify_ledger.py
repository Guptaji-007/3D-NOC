#!/usr/bin/env python3
import json, sys

GW, GL, GH = 16, 8, 4
NODES = GW * GL * GH

led = json.load(open("mapping/task_ledger.json"))
traffic = [l.split() for l in open("mapping/test_traffic.txt") if l.strip()]

led_edges = [e for a in led["apps"] for e in a["edges"]]

errs = []

# 3a. one ledger edge per traffic row
if len(led_edges) != len(traffic):
    errs.append(f"count mismatch: {len(led_edges)} ledger edges vs {len(traffic)} traffic rows")

# 3b. each ledger edge reproduces its traffic row (src dst pir por on off)
for i, (e, row) in enumerate(zip(led_edges, traffic)):
    if len(row) < 6:
        errs.append(f"row {i}: <6 fields: {row}"); continue
    s, d, pir, por, on, off = int(row[0]), int(row[1]), float(row[2]), float(row[3]), int(row[4]), int(row[5])
    if (s, d, on, off) != (e["src_node"], e["dst_node"], e["window_on"], e["window_off"]):
        errs.append(f"row {i}: traffic {(s,d,on,off)} != ledger {(e['src_node'],e['dst_node'],e['window_on'],e['window_off'])}")
    if abs(pir - e["pir"]) > 1e-6 or abs(por - e["pir"]) > 1e-6:
        errs.append(f"row {i}: pir {pir}/{por} != ledger {e['pir']}")
    exp = e["pir"] * (e["window_off"] - e["window_on"])
    if abs(exp - e["expected_packets"]) > 1e-3:
        errs.append(f"row {i}: expected_packets {e['expected_packets']} != {exp:.3f}")

# 3c. node IDs in range, windows sane
for i, e in enumerate(led_edges):
    for k in ("src_node", "dst_node"):
        if not 0 <= e[k] < NODES:
            errs.append(f"edge {i}: {k}={e[k]} out of [0,{NODES})")
    if not e["window_on"] < e["window_off"]:
        errs.append(f"edge {i}: window_on {e['window_on']} >= window_off {e['window_off']}")

# 3d. every task_nodes entry references a valid node; every edge endpoint task is listed
for a in led["apps"]:
    tn = {t["task"]: t["node"] for t in a["task_nodes"]}
    for n in tn.values():
        if not 0 <= n < NODES:
            errs.append(f"app {a['id']}: task_node {n} out of range")
    for e in a["edges"]:
        for tk in ("src_task", "dst_task"):
            if e[tk] not in tn:
                errs.append(f"app {a['id']}: edge {tk}={e[tk]} not in task_nodes")
            elif tn[e[tk]] != e[{"src_task":"src_node","dst_task":"dst_node"}[tk]]:
                errs.append(f"app {a['id']}: edge {tk} node disagrees with task_nodes")

if errs:
    print("FAIL"); [print("  -", x) for x in errs]; sys.exit(1)
print(f"OK: {len(led['apps'])} apps, {len(led_edges)} edges == {len(traffic)} traffic rows, "
      f"nodes in range, windows valid, task_nodes consistent")
