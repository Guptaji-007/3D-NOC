#!/usr/bin/env python3
"""Mutation testing: proves each stage check actually detects its fault.

A check that never fires proves nothing. This builds a known-good fixture,
then injects one specific defect at a time and asserts that the corresponding
check ID reports FAIL. If a mutation is reported CAUGHT, that check is doing
real work; MISSED means the check is vacuous and must be fixed.

    python3 test_mutations.py
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

MESH = {"gw": 16, "gl": 8, "gh": 4, "nodes_per_layer": 128, "total_nodes": 512}
APPS = [
    {"id": 1, "runtime": 100, "placed_epoch": 0,
     "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
     "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                "pir": 0.2, "comm_volume": 200, "window_on": 0,
                "window_off": 100, "expected_packets": 20.0}]},
    {"id": 2, "runtime": 300, "placed_epoch": 0,
     "task_nodes": [{"task": 0, "node": 100}, {"task": 1, "node": 101}],
     "edges": [{"src_task": 0, "dst_task": 1, "src_node": 100, "dst_node": 101,
                "pir": 0.1, "comm_volume": 100, "window_on": 0,
                "window_off": 300, "expected_packets": 30.0}]},
    {"id": 3, "runtime": 90, "placed_epoch": 0,
     "task_nodes": [{"task": 0, "node": 10}, {"task": 1, "node": 26}],
     "edges": [{"src_task": 0, "dst_task": 1, "src_node": 10, "dst_node": 26,
                "pir": 0.3, "comm_volume": 300, "window_on": 0,
                "window_off": 90, "expected_packets": 27.0}]},
]
TRAFFIC = "44 40 0.2 0.2 0 100\n100 101 0.1 0.1 0 300\n10 26 0.3 0.3 0 90\n"


def flow(s, d, pir, on, off, fl, pk, lfc):
    return {"src": s, "dst": d, "pir": pir, "window_on": on, "window_off": off,
            "received_flits": fl, "received_packets": pk, "last_flit_cycle": lfc}


def build(root: Path) -> None:
    b, m, e = root / "bin", root / "mapping", root / "bin" / "epoch_traffic"
    e.mkdir(parents=True); m.mkdir(parents=True)
    ledger = {"mesh": MESH, "pir_base": 0.001, "apps": APPS}
    (m / "task_ledger.json").write_text(json.dumps(ledger))
    (m / "test_traffic.txt").write_text(TRAFFIC)
    (b / "task_ledger.json").write_text(json.dumps(ledger))
    (b / "traffic_pair.txt").write_text(TRAFFIC)
    (e / "traffic_epoch_001.txt").write_text("100 101 0.1 0.1 100 200\n")
    (e / "traffic_epoch_002.txt").write_text("100 101 0.1 0.1 200 300\n")
    (e / "runtime_state_epoch_001.json").write_text(json.dumps({"epoch": 1, "cycle": 100, "flows": [
        flow(44, 40, 0.2, 0, 100, 160, 20, 98), flow(100, 101, 0.1, 0, 300, 80, 10, 97),
        flow(10, 26, 0.3, 0, 90, 216, 27, 89)]}))
    (e / "runtime_state_epoch_002.json").write_text(json.dumps({"epoch": 2, "cycle": 200, "flows": [
        flow(100, 101, 0.1, 100, 200, 160, 20, 198)]}))
    (e / "runtime_state_epoch_003.json").write_text(json.dumps({"epoch": 3, "cycle": 300, "flows": [
        flow(100, 101, 0.1, 200, 300, 240, 30, 297)]}))
    (e / "resume_epoch_001.txt").write_text(
        "# epoch 1\nS 1 done 0 0\nS 2 running 0 100\nS 3 done 0 0\nP 2 0 100\nP 2 1 101\n")
    (e / "resume_epoch_002.txt").write_text(
        "# epoch 2\nS 1 done 0 0\nS 2 running 0 100\nS 3 done 0 0\nP 2 0 100\nP 2 1 101\n")
    (e / "completed_apps.json").write_text(json.dumps({"done": [1, 2, 3], "armed": {"2": 200}}))


# --- mutation helpers ------------------------------------------------------

def edit_text(p: Path, old: str, new: str):
    def f(root: Path):
        t = root / p
        t.write_text(t.read_text().replace(old, new, 1))
    return f


def append_text(p: Path, extra: str):
    def f(root: Path):
        t = root / p
        t.write_text(t.read_text() + extra)
    return f


def write_text(p: Path, content: str):
    def f(root: Path):
        (root / p).write_text(content)
    return f


def edit_json(p: Path, mutate):
    def f(root: Path):
        t = root / p
        d = json.loads(t.read_text())
        mutate(d)
        t.write_text(json.dumps(d))
    return f


MT = Path("mapping/test_traffic.txt")
ML = Path("mapping/task_ledger.json")
E = Path("bin/epoch_traffic")

S1 = ("test_stage1_mapping.py", ["--mapping-dir", "mapping"])
S2 = ("test_stage2_measurement.py", ["--bin-dir", "bin"])
S4 = ("test_stage4_handoff.py", ["--bin-dir", "bin"])
S5 = ("test_stage5_endtoend.py", ["--bin-dir", "bin"])

MUTATIONS = [
    # (check id, description, stage, mutation)
    ("S1.3", "traffic row count != ledger edge count", S1,
     append_text(MT, "1 2 0.1 0.1 0 10\n")),
    ("S1.4", "a traffic row disagrees with its ledger edge", S1,
     edit_text(MT, "44 40", "45 40")),
    ("S1.5", "row carries t_period (would re-fire forever)", S1,
     edit_text(MT, "0.2 0.2 0 100", "0.2 0.2 0 100 101")),
    ("S1.6", "node ID outside the mesh", S1, edit_text(MT, "44 40", "999 40")),
    ("S1.7", "PIR outside (0,1]", S1, edit_text(MT, "0.2 0.2", "1.7 1.7")),
    ("S1.8", "inverted window (on >= off)", S1, edit_text(MT, "0.2 0.2 0 100", "0.2 0.2 100 0")),
    ("S1.9", "a flow addressed to itself", S1, edit_text(MT, "44 40", "40 40")),
    ("S1.10", "expected_packets != pir * runtime", S1,
     edit_json(ML, lambda d: d["apps"][0]["edges"][0].update(expected_packets=999))),
    ("S1.11", "edge endpoint disagrees with task_nodes", S1,
     edit_json(ML, lambda d: d["apps"][0]["task_nodes"][0].update(node=7))),
    ("S1.12", "duplicate application IDs", S1,
     edit_json(ML, lambda d: d["apps"][1].update(id=1))),
    ("S1.14", "two tasks placed on the same core", S1,
     edit_json(ML, lambda d: d["apps"][1]["task_nodes"][0].update(node=44))),
    ("S1.16", "initial ledger stamped with a non-zero placed_epoch", S1,
     edit_json(ML, lambda d: d["apps"][0].update(placed_epoch=5))),

    ("S2.3", "epoch field disagrees with filename", S2,
     edit_json(E / "runtime_state_epoch_002.json", lambda d: d.update(epoch=99))),
    ("S2.4", "simulated cycle does not advance", S2,
     edit_json(E / "runtime_state_epoch_002.json", lambda d: d.update(cycle=50))),
    ("S2.5", "state reports a flow absent from the loaded table", S2,
     edit_json(E / "runtime_state_epoch_002.json",
               lambda d: d["flows"].append(flow(7, 8, 0.1, 0, 10, 5, 1, 5)))),
    ("S2.6", "negative flit count", S2,
     edit_json(E / "runtime_state_epoch_002.json",
               lambda d: d["flows"][0].update(received_flits=-5))),
    ("S2.7", "more packets than flits", S2,
     edit_json(E / "runtime_state_epoch_002.json",
               lambda d: d["flows"][0].update(received_packets=9999))),
    ("S2.8", "a flit arriving after the current cycle", S2,
     edit_json(E / "runtime_state_epoch_002.json",
               lambda d: d["flows"][0].update(last_flit_cycle=99999))),
    ("S2.10", "zero delivery but a real last_flit_cycle", S2,
     edit_json(E / "runtime_state_epoch_002.json",
               lambda d: d["flows"][0].update(received_flits=0, received_packets=0,
                                              last_flit_cycle=50))),
    ("S2.11", "delivery count goes backwards", S2,
     edit_json(E / "runtime_state_epoch_003.json",
               lambda d: d["flows"][0].update(received_flits=1))),
    ("S2.12", "packet count goes backwards", S2,
     edit_json(E / "runtime_state_epoch_003.json",
               lambda d: d["flows"][0].update(received_packets=1))),

    ("S4.2", "invalid status string in the handoff", S4,
     edit_text(E / "resume_epoch_001.txt", "S 2 running", "S 2 zombie")),
    ("S4.3", "negative remaining budget", S4,
     edit_text(E / "resume_epoch_001.txt", "S 2 running 0 100", "S 2 running 0 -5")),
    ("S4.4", "handed-back placement outside the mesh", S4,
     edit_text(E / "resume_epoch_001.txt", "P 2 0 100", "P 2 0 99999")),
    ("S4.5", "placement handed back for a non-running app", S4,
     append_text(E / "resume_epoch_001.txt", "P 1 0 44\n")),
    ("S4.6", "a finished app given injection budget", S4,
     edit_text(E / "resume_epoch_001.txt", "S 1 done 0 0", "S 1 done 0 50")),
    ("S4.7", "a finished app reported unfinished later", S4,
     edit_text(E / "resume_epoch_002.txt", "S 1 done 0 0", "S 1 running 0 50")),
    ("S4.8", "a RUNNING app relocated between epochs", S4,
     edit_text(E / "resume_epoch_002.txt", "P 2 0 100", "P 2 0 222")),

    ("S5.2", "generated row carries t_period", S5,
     write_text(E / "traffic_epoch_001.txt", "100 101 0.1 0.1 100 200 201\n")),
    ("S5.3", "generated PIR out of range", S5,
     write_text(E / "traffic_epoch_001.txt", "100 101 9.9 9.9 100 200\n")),
    ("S5.4", "generated window inverted", S5,
     write_text(E / "traffic_epoch_001.txt", "100 101 0.1 0.1 200 100\n")),
    ("S5.6", "a window rewinds into the past", S5,
     write_text(E / "traffic_epoch_002.txt", "100 101 0.1 0.1 5 60\n")),
    ("S5.8", "the finished-app set shrinks", S5,
     edit_text(E / "resume_epoch_002.txt", "S 3 done 0 0", "S 3 pending 0 90")),
    ("S5.9", "a dropped flow returns to the schedule", S5,
     write_text(E / "traffic_epoch_002.txt",
                "100 101 0.1 0.1 200 300\n44 40 0.2 0.2 200 300\n")),
    ("S5.10", "an app armed for longer than its runtime", S5,
     edit_json(E / "completed_apps.json", lambda d: d.update(armed={"2": 99999}))),
]


def main() -> int:
    caught, missed = 0, []
    print("=" * 72)
    print("MUTATION TESTING — each injected defect must be CAUGHT by its check")
    print("=" * 72)

    for ident, desc, (script, argv), mutate in MUTATIONS:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            build(root)
            try:
                mutate(root)
            except Exception as exc:  # mutation itself broke
                missed.append((ident, desc, f"mutation error: {exc}"))
                print(f"  [ERROR ]  {ident:<6} {desc}  ({exc})")
                continue
            r = subprocess.run([sys.executable, str(HERE / script), *argv],
                               cwd=root, capture_output=True, text=True)
            hit = re.search(rf"\[FAIL\]\s+{re.escape(ident)}\b", r.stdout)
            if hit:
                caught += 1
                print(f"  [CAUGHT]  {ident:<6} {desc}")
            else:
                missed.append((ident, desc, r.stdout[-400:]))
                print(f"  [MISSED]  {ident:<6} {desc}   <-- check is vacuous!")

    print("-" * 72)
    print(f"{caught}/{len(MUTATIONS)} mutations caught")
    if missed:
        print("\nMISSED (these checks do not actually detect their fault):")
        for ident, desc, out in missed:
            print(f"  {ident} {desc}")
        return 1
    print("\nEvery check was proven to fire on the defect it is meant to detect.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
