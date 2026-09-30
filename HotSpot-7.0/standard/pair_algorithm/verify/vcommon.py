"""Shared helpers for the step-by-step mapper verification scripts."""
from __future__ import annotations

import json
import re
from pathlib import Path


class Checker:
    def __init__(self, title: str):
        self.title = title
        self.passed = self.failed = 0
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

    def info(self, text: str) -> None:
        print(f"         {text}")

    def done(self) -> int:
        print(f"---- {self.title}: {self.passed} passed, {self.failed} failed")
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
