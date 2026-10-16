"""Shared helpers for the step-by-step mapper verification scripts."""
from __future__ import annotations

import json
import re
from pathlib import Path


class Checker:
    def __init__(self, title: str):
        self.title = title
        self.passed = self.failed = 0
        self.effects: list[tuple[str, bool]] = []
        print(f"\n==== {title} ====")

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        if not ok and detail:
            for line in str(detail).splitlines()[:6]:
                print(f"         {line}")
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        return ok

    def effect(self, label: str, ok: bool, detail: str = "") -> bool:
        """A research outcome, not a correctness property: does the term do
        what it is meant to ON THIS WORKLOAD. Reported, never a failure -
        a negative result is a finding, not a bug, and must not be tuned
        away to make a check pass."""
        mark = "EFFECT: yes" if ok else "EFFECT: no "
        print(f"  [{mark}] {label}")
        if not ok and detail:
            for line in str(detail).splitlines()[:6]:
                print(f"         {line}")
        self.effects.append((label, ok))
        return ok

    def info(self, text: str) -> None:
        print(f"         {text}")

    def done(self) -> int:
        eff = ""
        if self.effects:
            yes = sum(1 for _, ok in self.effects if ok)
            eff = f"; effect {yes}/{len(self.effects)} confirmed"
        print(f"---- {self.title}: {self.passed} passed, {self.failed} failed{eff}")
        return 0 if self.failed == 0 else 1


def epoch_dir(run: Path) -> Path:
    """Accept either a harness output dir or an epoch_traffic dir."""
    return run / "epoch_traffic" if (run / "epoch_traffic").is_dir() else run


def numbered(d: Path, pattern: str) -> dict[int, Path]:
    rx = re.compile(pattern)
    out = {}
    for p in d.iterdir():
        m = rx.fullmatch(p.name)
        if m:
            out[int(m.group(1))] = p
    return dict(sorted(out.items()))


def resumes(d: Path) -> dict[int, Path]:
    return numbered(d, r"resume_epoch_(\d+)\.txt")


def ledgers(d: Path) -> dict[int, Path]:
    return numbered(d, r"ledger_epoch_(\d+)\.json")


def tables(d: Path) -> dict[int, Path]:
    return numbered(d, r"traffic_epoch_(\d+)\.txt")


def states(d: Path) -> dict[int, Path]:
    return numbered(d, r"runtime_state_epoch_(\d+)\.json")


def read_resume(path: Path) -> dict:
    """-> {"S": {app: {...}}, "P": {app: {task: node}}, "H": {node: heat}}"""
    out = {"S": {}, "P": {}, "H": {}}
    for line in path.read_text().splitlines():
        f = line.split()
        if not f or f[0].startswith("#"):
            continue
        if f[0] == "S":
            out["S"][int(f[1])] = {
                "status": f[2],
                "placed_epoch": int(f[3]) if len(f) > 3 else 0,
                "remaining": int(f[4]) if len(f) > 4 else 0,
                "origin": int(f[5]) if len(f) > 5 else -1}
        elif f[0] == "P":
            out["P"].setdefault(int(f[1]), {})[int(f[2])] = int(f[3])
        elif f[0] == "H":
            out["H"][int(f[1])] = float(f[2])
    return out


def arming_log(d: Path) -> list[dict]:
    p = d / "arming_log.jsonl"
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def durable(d: Path) -> dict:
    p = d / "completed_apps.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def summary(run: Path) -> dict:
    p = run / "summary.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def ledger_nodes(ledger: dict) -> dict[int, list[int]]:
    """app id -> physical nodes its tasks occupy"""
    return {int(a["id"]): [tn["node"] for tn in a.get("task_nodes", [])]
            for a in ledger.get("apps", [])}


def run_mapper(mapper: Path, graph: Path, resume: Path, extra: list[str],
               start: int = 100, epoch: int = 100, index: int = 1):
    """Run the mapper on one resume epoch, as the generator would.
    Returns (traffic table bytes, ledger dict, stdout)."""
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAPPER_")}
    r = subprocess.run([str(mapper.resolve()), str(graph.resolve()),
                        "--resume", str(Path(resume).resolve()),
                        "--start", str(start), "--epoch", str(epoch),
                        "--epoch-index", str(index), *extra],
                       cwd=mapper.resolve().parent, env=env,
                       capture_output=True, text=True, check=True)
    m = mapper.resolve().parent / "mapping"
    return ((m / "test_traffic.txt").read_bytes(),
            json.loads((m / "task_ledger.json").read_text()), r.stdout)


def placement_problems(ledger: dict, pinned: dict) -> list[str]:
    """Cores held by two applications whose windows overlap in time, and
    running applications that were moved off their pinned cores."""
    span = {a["id"]: (min(e["window_on"] for e in a["edges"]),
                      max(e["window_off"] for e in a["edges"]))
            for a in ledger["apps"] if a["edges"]}
    users, out = {}, []
    for a in ledger["apps"]:
        for tn in a["task_nodes"]:
            users.setdefault(tn["node"], []).append(a["id"])
    for node, ids in users.items():
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                if x in span and y in span and \
                        span[x][0] < span[y][1] and span[y][0] < span[x][1]:
                    out.append(f"node {node}: apps {x} and {y} overlap in time")
    for a in ledger["apps"]:
        want = pinned.get(a["id"])
        if want is not None and \
                {tn["task"]: tn["node"] for tn in a["task_nodes"]} != want:
            out.append(f"running app {a['id']} was moved")
    return out
