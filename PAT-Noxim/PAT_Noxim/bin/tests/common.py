"""Shared harness for the stage-by-stage correctness tests."""
from __future__ import annotations

import glob
import json
import re
import sys
from pathlib import Path

STATE_RE = re.compile(r"runtime_state_epoch_(\d+)\.json$")
TRAFFIC_RE = re.compile(r"traffic_epoch_(\d+)\.txt$")
RESUME_RE = re.compile(r"resume_epoch_(\d+)\.txt$")


class Checker:
    """Collects named PASS/FAIL results and prints a stage report."""

    def __init__(self, stage: str, description: str):
        self.stage = stage
        self.description = description
        self.results: list[tuple[str, str, bool, str]] = []
        self.skipped = False
        self.skip_reason = ""

    def check(self, ident: str, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append((ident, name, bool(ok), detail))
        return bool(ok)

    def skip(self, reason: str) -> None:
        self.skipped = True
        self.skip_reason = reason

    def report(self) -> int:
        print(f"\n{'=' * 72}")
        print(f"{self.stage} — {self.description}")
        print("=" * 72)
        if self.skipped:
            print(f"  SKIPPED: {self.skip_reason}")
            return 0
        if not self.results:
            print("  SKIPPED: no checks ran")
            return 0
        for ident, name, ok, detail in self.results:
            print(f"  [{'PASS' if ok else 'FAIL'}] {ident:<6} {name}")
            if not ok and detail:
                for line in str(detail).splitlines()[:6]:
                    print(f"           {line}")
        passed = sum(1 for _, _, ok, _ in self.results if ok)
        print(f"  ---- {passed}/{len(self.results)} checks passed")
        return 0 if passed == len(self.results) else 1


def numbered(pattern: str, regex: re.Pattern) -> list[tuple[int, Path]]:
    out = []
    for p in glob.glob(pattern):
        m = regex.search(p)
        if m:
            out.append((int(m.group(1)), Path(p)))
    return sorted(out)


def read_traffic(path: Path) -> list[dict]:
    """Parse a Noxim traffic table. Keeps raw field count for the t_period check."""
    rows = []
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("%"):
            continue
        f = line.split()
        if len(f) < 6:
            raise ValueError(f"{path}:{lineno}: fewer than 6 fields: {line!r}")
        rows.append({
            "line": lineno, "nfields": len(f),
            "src": int(f[0]), "dst": int(f[1]),
            "pir": float(f[2]), "por": float(f[3]),
            "on": int(f[4]), "off": int(f[5]),
            "t_period": int(f[6]) if len(f) >= 7 else None,
        })
    return rows


def read_resume(path: Path) -> tuple[dict[int, dict], dict[int, dict[int, int]]]:
    """Parse a resume handoff file -> (status_by_app, placement_by_app)."""
    status: dict[int, dict] = {}
    placement: dict[int, dict[int, int]] = {}
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        f = line.split()
        if f[0] == "S":
            if len(f) < 3:
                raise ValueError(f"{path}:{lineno}: malformed S line: {line!r}")
            status[int(f[1])] = {
                "status": f[2],
                "placed_epoch": int(f[3]) if len(f) > 3 else 0,
                "remaining": int(f[4]) if len(f) > 4 else 0,
                "origin": int(f[5]) if len(f) > 5 else -1,
            }
        elif f[0] == "P":
            if len(f) < 4:
                raise ValueError(f"{path}:{lineno}: malformed P line: {line!r}")
            placement.setdefault(int(f[1]), {})[int(f[2])] = int(f[3])
        elif f[0] in ("H", "C", "T"):
            # measured tile heat / congestion / temperature for the placement
            # objective; validated by the mapper verification, not needed by
            # these checks
            if len(f) < 3:
                raise ValueError(f"{path}:{lineno}: malformed {f[0]} line: {line!r}")
        else:
            raise ValueError(f"{path}:{lineno}: unknown tag {f[0]!r}")
    return status, placement


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def default_bin_dir() -> Path:
    """Locate the noxim bin directory regardless of where the test is invoked.

    Running `python3 tests/test_x.py` from inside tests/ would otherwise look
    for epoch_traffic/ in the wrong place and report a misleading SKIP.
    """
    here = Path.cwd()
    for candidate in (here, here.parent, Path(__file__).resolve().parent.parent):
        if (candidate / "epoch_traffic").is_dir() or (candidate / "traffic_pair.txt").is_file():
            return candidate
    return here
