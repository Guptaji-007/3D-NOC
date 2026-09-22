#!/usr/bin/env python3
"""Correctness test suite for generate_epoch_traffic.py.

Runs entirely against the Python generator - no SystemC/Noxim build needed -
so it can be run on the dev machine, not only the simulation VM. Each test
targets one specific correctness rule from the design (see
DYNAMIC_TRAFFIC_CORRECTNESS_TESTS.md) and either exercises the real CLI
(subprocess, so it tests exactly what Noxim invokes) or imports the module
directly to hit an internal function.

Usage:
    python3 test_generator_correctness.py
Exit code 0 = all pass, 1 = at least one failure. Prints a PASS/FAIL line per
test plus a summary count, suitable for pasting into a report.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "generate_epoch_traffic.py"

spec = importlib.util.spec_from_file_location("generate_epoch_traffic", GEN)
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)  # type: ignore[union-attr]

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, condition, detail))


def run_cli(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GEN), *args],
                          capture_output=True, text=True)


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj), encoding="utf-8")


def make_ledger(tmp: Path, apps: list[dict]) -> Path:
    path = tmp / "ledger.json"
    write_json(path, {"mesh": {"gw": 16, "gl": 8, "gh": 4,
                               "nodes_per_layer": 128, "total_nodes": 512},
                      "pir_base": 0.001, "apps": apps})
    return path


def make_state(tmp: Path, epoch: int, cycle: int, flows: list[dict], name=None) -> Path:
    path = tmp / (name or f"runtime_state_epoch_{epoch:03d}.json")
    write_json(path, {"epoch": epoch, "cycle": cycle, "flows": flows})
    return path


# --------------------------------------------------------------------------
# Rule: a finished application's traffic is never re-emitted, and a
# completed flow can never revert to "in progress".
# --------------------------------------------------------------------------

def test_completed_app_never_revived():
    """Regression for bug #1 (oscillation): a flow absent from the current
    runtime_state (because its app was already dropped) must NOT be read as
    'zero received', which would undo a completed application."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 1, "runtime": 100, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                       "pir": 0.2, "comm_volume": 200, "window_on": 0,
                       "window_off": 100, "expected_packets": 20}]}])

        s1 = make_state(tmp, 1, 100, [
            {"src": 44, "dst": 40, "pir": 0.2, "window_on": 0, "window_off": 100,
             "received_flits": 160, "received_packets": 20, "last_flit_cycle": 98}])
        r1 = run_cli(["--ledger", str(ledger), "--state", str(s1),
                     "--output", str(tmp / "t1.txt"), "--epoch-cycles", "100"])
        check("completed_app_never_revived: epoch 1 marks app done",
             r1.returncode == 1,  # non-mapper path: no rows left -> exit 1
             r1.stderr.strip())

        # Simulate two more epochs where the flow is ABSENT from the state
        # (as it would be once Noxim's table no longer contains it).
        for n in (2, 3):
            sN = make_state(tmp, n, n * 100, [])
            rN = run_cli(["--ledger", str(ledger), "--state", str(sN),
                         "--output", str(tmp / f"t{n}.txt"), "--epoch-cycles", "100"])
            check(f"completed_app_never_revived: epoch {n} still complete "
                 f"(app 1 not reactivated)",
                 rN.returncode == 1 and "complete" in rN.stderr,
                 rN.stderr.strip())


def test_sticky_done_survives_ledger_truncation():
    """Regression for bug #2: once the mapper drops a finished app from the
    ledger it disappears from the app list entirely - completion must still
    be reported from the durable completed_apps.json, not re-derived from
    ledger membership."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger_path = tmp / "ledger.json"
        write_json(ledger_path, {
            "mesh": {"gw": 16, "gl": 8, "gh": 4, "total_nodes": 512}, "pir_base": 0.001,
            "apps": [
                {"id": 1, "runtime": 100, "placed_epoch": 0,
                 "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
                 "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                           "pir": 0.2, "comm_volume": 200, "window_on": 0,
                           "window_off": 100, "expected_packets": 20}]},
                {"id": 2, "runtime": 300, "placed_epoch": 0,
                 "task_nodes": [{"task": 0, "node": 10}, {"task": 1, "node": 26}],
                 "edges": [{"src_task": 0, "dst_task": 1, "src_node": 10, "dst_node": 26,
                           "pir": 0.5, "comm_volume": 500, "window_on": 0,
                           "window_off": 300, "expected_packets": 150}]}]})

        s1 = make_state(tmp, 1, 100, [
            {"src": 44, "dst": 40, "pir": 0.2, "window_on": 0, "window_off": 100,
             "received_flits": 160, "received_packets": 20, "last_flit_cycle": 98},
            {"src": 10, "dst": 26, "pir": 0.5, "window_on": 0, "window_off": 300,
             "received_flits": 200, "received_packets": 25, "last_flit_cycle": 99}])
        run_cli(["--ledger", str(ledger_path), "--state", str(s1),
                "--output", str(tmp / "t1.txt"), "--epoch-cycles", "100"])

        # The mapper now rewrites the ledger WITHOUT app 1 (it was dropped).
        write_json(ledger_path, {
            "mesh": {"gw": 16, "gl": 8, "gh": 4, "total_nodes": 512}, "pir_base": 0.001,
            "apps": [
                {"id": 2, "runtime": 300, "placed_epoch": 0,
                 "task_nodes": [{"task": 0, "node": 10}, {"task": 1, "node": 26}],
                 "edges": [{"src_task": 0, "dst_task": 1, "src_node": 10, "dst_node": 26,
                           "pir": 0.5, "comm_volume": 500, "window_on": 100,
                           "window_off": 200, "expected_packets": 150}]}]})
        s2 = make_state(tmp, 2, 200, [
            {"src": 10, "dst": 26, "pir": 0.5, "window_on": 100, "window_off": 200,
             "received_flits": 400, "received_packets": 50, "last_flit_cycle": 199}])
        report = tmp / "report2.json"
        r2 = run_cli(["--ledger", str(ledger_path), "--state", str(s2),
                     "--output", str(tmp / "t2.txt"), "--epoch-cycles", "100",
                     "--report", str(report)])
        status = json.loads(report.read_text())["apps"] if report.is_file() else {}
        check("sticky_done: app 1 still reported 'done' though absent from ledger",
             status.get("1") == "done", f"status={status}")

        out2 = (tmp / "t2.txt")
        emitted_app1 = out2.is_file() and " 44 40 " in (" " + out2.read_text())
        check("sticky_done: app 1's traffic never re-emitted",
             not emitted_app1, out2.read_text() if out2.is_file() else "(no file)")


# --------------------------------------------------------------------------
# Rule: an invalid table is rejected before it can reach Noxim.
# --------------------------------------------------------------------------

def test_out_of_range_node_rejected():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 1, "runtime": 100, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 999}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 999, "dst_node": 40,
                       "pir": 0.2, "comm_volume": 200, "window_on": 0,
                       "window_off": 100, "expected_packets": 20}]}])
        check("out_of_range_node: bad ledger (node 999 >= 512) fails to load",
             _raises(lambda: gen.load_ledger(ledger)))


def test_bad_pir_rejected():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        rows = [(44, 40, 1.5, 1.5, 0, 5, 1)]  # pir out of [0,1]
        ledger = {"mesh": {"total_nodes": 512}, "apps": []}
        status = {}
        errors = gen.check_invariants(rows, ledger, status, 0, 100)
        check("bad_pir_rejected: pir=1.5 caught by check_invariants",
             any("pir" in e.lower() for e in errors), str(errors))


def test_past_window_rejected():
    with tempfile.TemporaryDirectory() as td:
        rows = [(44, 40, 0.2, 0.2, 5, 50, 1)]  # window starts before `start`
        ledger = {"mesh": {"total_nodes": 512}, "apps": []}
        errors = gen.check_invariants(rows, ledger, {}, 100, 200)
        check("past_window_rejected: window_on(5) < cycle(100) caught",
             any("before" in e or "start" in e for e in errors), str(errors))


def test_inverted_window_rejected():
    rows = [(44, 40, 0.2, 0.2, 100, 90, 1)]  # on >= off
    ledger = {"mesh": {"total_nodes": 512}, "apps": []}
    errors = gen.check_invariants(rows, ledger, {}, 100, 200)
    check("inverted_window_rejected: window_on >= window_off caught",
         len(errors) > 0, str(errors))


def test_no_rows_rejected():
    errors = gen.check_invariants([], {"mesh": {"total_nodes": 512}}, {}, 0, 100)
    check("no_rows_rejected: empty row list is flagged, not silently written",
         len(errors) > 0, str(errors))


def test_all_done_writes_nothing():
    """When every application is finished, the generator must exit non-zero
    and must NOT write an output file - Noxim then keeps the last valid
    table instead of loading an (accidentally) empty one."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 1, "runtime": 50, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 1}, {"task": 1, "node": 2}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 1, "dst_node": 2,
                       "pir": 0.5, "comm_volume": 500, "window_on": 0,
                       "window_off": 50, "expected_packets": 25}]}])
        s1 = make_state(tmp, 1, 50, [
            {"src": 1, "dst": 2, "pir": 0.5, "window_on": 0, "window_off": 50,
             "received_flits": 200, "received_packets": 25, "last_flit_cycle": 49}])
        out = tmp / "traffic.txt"
        r = run_cli(["--ledger", str(ledger), "--state", str(s1),
                    "--output", str(out), "--epoch-cycles", "50"])
        check("all_done_writes_nothing: exits non-zero", r.returncode != 0, r.stderr)
        check("all_done_writes_nothing: no output file created", not out.is_file(),
             f"exists={out.is_file()}")


# --------------------------------------------------------------------------
# Rule: an emitted row must never carry a t_period field (6 fields only) -
# regression for bug #3 (traffic re-firing forever).
# --------------------------------------------------------------------------

def test_no_periodic_field_emitted():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 1, "runtime": 100, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                       "pir": 0.2, "comm_volume": 200, "window_on": 0,
                       "window_off": 100, "expected_packets": 20}]}])
        s1 = make_state(tmp, 1, 50, [
            {"src": 44, "dst": 40, "pir": 0.2, "window_on": 0, "window_off": 100,
             "received_flits": 40, "received_packets": 5, "last_flit_cycle": 48}])
        out = tmp / "traffic.txt"
        run_cli(["--ledger", str(ledger), "--state", str(s1),
                "--output", str(out), "--epoch-cycles", "50"])
        text = out.read_text() if out.is_file() else ""
        fields_ok = bool(text) and all(len(l.split()) == 6
                                       for l in text.splitlines() if l.strip())
        check("no_periodic_field_emitted: every row has exactly 6 fields",
             fields_ok, repr(text))


# --------------------------------------------------------------------------
# Rule: cumulative injection per application is bounded by its runtime.
# --------------------------------------------------------------------------

def test_injection_budget_caps_at_runtime():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger_path = tmp / "ledger.json"
        write_json(ledger_path, {
            "mesh": {"total_nodes": 512}, "pir_base": 0.001,
            "apps": [{"id": 7, "runtime": 353, "placed_epoch": 0,
                     "task_nodes": [{"task": 0, "node": 10}, {"task": 1, "node": 26}],
                     "edges": [{"src_task": 0, "dst_task": 1, "src_node": 10,
                               "dst_node": 26, "pir": 0.5, "comm_volume": 500,
                               "window_on": 0, "window_off": 353,
                               "expected_packets": 9999}]}]})  # unreachable target

        total_armed = 0
        stopped_at = None
        for i in range(1, 7):
            cyc, pkts = i * 100, i * 5  # always progressing, never quiescent
            sN = make_state(tmp, i, cyc, [
                {"src": 10, "dst": 26, "pir": 0.5, "window_on": 0, "window_off": 353,
                 "received_flits": pkts * 8, "received_packets": pkts,
                 "last_flit_cycle": cyc}])
            out = tmp / f"t{i}.txt"
            r = run_cli(["--ledger", str(ledger_path), "--state", str(sN),
                        "--output", str(out), "--epoch-cycles", "100"])
            if r.returncode != 0:
                stopped_at = i
                break
            row = out.read_text().split()
            total_armed += int(row[5]) - int(row[4])

        check("injection_budget_caps_at_runtime: total armed cycles == app runtime",
             total_armed == 353, f"total_armed={total_armed}, stopped_at={stopped_at}")
        check("injection_budget_caps_at_runtime: generator eventually stops "
             "(unreachable delivery target does not run forever)",
             stopped_at is not None and stopped_at <= 6,
             f"stopped_at={stopped_at}")


# --------------------------------------------------------------------------
# Rule: re-placed flows never inherit a previous occupant's delivery history.
# --------------------------------------------------------------------------

def test_replaced_flow_does_not_inherit_history():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 9, "runtime": 353, "placed_epoch": 2,  # placed AFTER epoch 1
             "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                       "pir": 0.023, "comm_volume": 23, "window_on": 200,
                       "window_off": 300, "expected_packets": 8}]}])
        make_state(tmp, 1, 100, [
            {"src": 44, "dst": 40, "pir": 0.023, "window_on": 0, "window_off": 353,
             "received_flits": 64, "received_packets": 8, "last_flit_cycle": 95}])
        s2 = make_state(tmp, 2, 200, [
            {"src": 44, "dst": 40, "pir": 0.023, "window_on": 200, "window_off": 300,
             "received_flits": 0, "received_packets": 0, "last_flit_cycle": -1}])
        report = tmp / "report.json"
        run_cli(["--ledger", str(ledger), "--state", str(s2),
                "--output", str(tmp / "t.txt"), "--epoch-cycles", "100",
                "--report", str(report)])
        status = json.loads(report.read_text())["apps"] if report.is_file() else {}
        check("replaced_flow_does_not_inherit_history: app 9 is 'pending', "
             "not falsely 'done' from the previous occupant's 8 packets",
             status.get("9") == "pending", f"status={status}")


# --------------------------------------------------------------------------
# Rule: identical inputs produce identical output (deterministic, auditable).
# --------------------------------------------------------------------------

def test_zero_volume_edge_is_trivially_delivered():
    """Regression: graph.xml contains edges with communication volume 0, giving
    pir = 0 and expected_packets = 0. Such a flow injects nothing, so nothing is
    ever received - meaning neither delivery rule can fire and the owning
    application could NEVER be observed complete. It would only ever finish by
    exhausting its injection budget. An edge with no data to send is complete by
    definition."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 5, "runtime": 100, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                       "pir": 0.0, "comm_volume": 0, "window_on": 0,
                       "window_off": 100, "expected_packets": 0.0}]}])
        s1 = make_state(tmp, 1, 50, [
            {"src": 44, "dst": 40, "pir": 0.0, "window_on": 0, "window_off": 100,
             "received_flits": 0, "received_packets": 0, "last_flit_cycle": -1}])
        report = tmp / "report.json"
        r = run_cli(["--ledger", str(ledger), "--state", str(s1),
                    "--output", str(tmp / "t.txt"), "--epoch-cycles", "50",
                    "--report", str(report)])
        status = json.loads(report.read_text())["apps"] if report.is_file() else {}
        check("zero_volume_edge_is_trivially_delivered: app with a zero-volume "
             "edge is observed done, not left running forever",
             r.returncode == 1 or status.get("5") == "done",
             f"rc={r.returncode} status={status} stderr={r.stderr.strip()[:200]}")


def test_determinism():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ledger = make_ledger(tmp, [
            {"id": 1, "runtime": 100, "placed_epoch": 0,
             "task_nodes": [{"task": 0, "node": 44}, {"task": 1, "node": 40}],
             "edges": [{"src_task": 0, "dst_task": 1, "src_node": 44, "dst_node": 40,
                       "pir": 0.2, "comm_volume": 200, "window_on": 0,
                       "window_off": 100, "expected_packets": 20}]}])
        s1 = make_state(tmp, 1, 50, [
            {"src": 44, "dst": 40, "pir": 0.2, "window_on": 0, "window_off": 100,
             "received_flits": 40, "received_packets": 5, "last_flit_cycle": 48}])

        out_a, out_b = tmp / "a.txt", tmp / "b.txt"
        run_cli(["--ledger", str(ledger), "--state", str(s1),
                "--output", str(out_a), "--epoch-cycles", "50",
                "--done-file", str(tmp / "done_a.json")])
        run_cli(["--ledger", str(ledger), "--state", str(s1),
                "--output", str(out_b), "--epoch-cycles", "50",
                "--done-file", str(tmp / "done_b.json")])
        check("determinism: two runs with identical input produce identical output",
             out_a.read_text() == out_b.read_text(),
             f"a={out_a.read_text()!r} b={out_b.read_text()!r}")


def _raises(fn) -> bool:
    try:
        fn()
        return False
    except Exception:
        return True


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    for name, ok, detail in RESULTS:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}")
        if not ok:
            print(f"       {detail}")
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
