#!/usr/bin/env python3
import json, glob, sys

traffic = [l.split() for l in open("traffic_pair.txt") if l.strip() and not l.startswith("%")]
traffic_pairs = {(int(r[0]), int(r[1])) for r in traffic}

states = sorted(glob.glob("epoch_traffic/runtime_state_epoch_*.json"))
if not states:
    print("FAIL: no runtime_state files"); sys.exit(1)

errs, prev = [], {}
for path in states:
    d = json.load(open(path))
    if "flows" not in d:
        print(f"FAIL: {path} has keys {list(d)} - no 'flows'.")
        print("      This file was written by a pre-Phase-2 noxim binary.")
        print("      Delete epoch_traffic/ and re-run noxim with the rebuilt binary.")
        sys.exit(1)
    flows = d["flows"]
    fp = {(f["src"], f["dst"]) for f in flows}
    if fp != traffic_pairs:
        errs.append(f"{path}: flow set != traffic set (missing {traffic_pairs-fp}, extra {fp-traffic_pairs})")
    for f in flows:
        k = (f["src"], f["dst"])
        if k in prev and f["received_flits"] < prev[k]:
            errs.append(f"{path}: {k} received_flits went {prev[k]} -> {f['received_flits']}")
        prev[k] = f["received_flits"]
        if f["received_flits"] < 0 or f["received_packets"] < 0:
            errs.append(f"{path}: {k} negative counts")
    print(f"{path}: cycle={d['cycle']} flows={len(flows)} "
          f"delivered={sum(f['received_flits'] for f in flows)} flits")

total_final = sum(f["received_flits"] for f in json.load(open(states[-1]))["flows"])
if total_final == 0:
    errs.append("last epoch shows 0 flits delivered overall - traffic not flowing?")

if errs:
    print("FAIL"); [print("  -", e) for e in errs]; sys.exit(1)
print("OK: flow set matches traffic, counts monotonic, delivery > 0")
