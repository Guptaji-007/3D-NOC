#!/usr/bin/env python3
"""Extract comparable metrics from Noxim run logs.

    python3 parse_results.py static.log dynamic.log [--ledger task_ledger.json]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# label -> (regex, cast). Each pattern captures one numeric field.
METRICS = [
    ("cycles executed",        r"\(\s*(\d+)\s+cycles executed\)",            int),
    ("received packets",       r"Total received packets\s*:\s*([\d.eE+-]+)", float),
    ("received flits",         r"Total received flits\s*:\s*([\d.eE+-]+)",   float),
    ("avg delay (cyc)",        r"Global average delay\s*:\s*([\d.eE+-]+)",   float),
    ("max delay (cyc)",        r"Max delay\s*:\s*([\d.eE+-]+)",              float),
    ("avg throughput",         r"Global average throughput\s*:\s*([\d.eE+-]+)", float),
    ("total energy (J)",       r"Total energy\s*:\s*([\d.eE+-]+)",           float),
]


def parse_log(path: Path) -> dict:
    text = path.read_text(errors="replace")
    out = {}
    for label, pattern, cast in METRICS:
        match = re.search(pattern, text)
        out[label] = cast(match.group(1)) if match else None

    # epoch-mode signals
    out["epochs"] = len(re.findall(r"Reloaded traffic epoch", text))
    out["generator failures"] = len(re.findall(r"Traffic generator failed", text))
    return out


def parse_temperature(path: Path) -> dict:
    if not path.is_file():
        return {"peak temp": None, "final avg temp": None}
    peak, last_avg = None, None
    for line in path.read_text().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 3:
            continue
        try:
            mx, avg = float(parts[1]), float(parts[2])
        except ValueError:
            continue
        peak = mx if peak is None else max(peak, mx)
        last_avg = avg
    return {"peak temp": peak, "final avg temp": last_avg}


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.4g}"
    return f"{value:,}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("static", type=Path)
    ap.add_argument("dynamic", type=Path)
    ap.add_argument("--static-temp", type=Path)
    ap.add_argument("--dynamic-temp", type=Path)
    ap.add_argument("--ledger", type=Path, default=Path("task_ledger.json"))
    args = ap.parse_args()

    left = parse_log(args.static)
    right = parse_log(args.dynamic)
    if args.static_temp:
        left.update(parse_temperature(args.static_temp))
    if args.dynamic_temp:
        right.update(parse_temperature(args.dynamic_temp))

    keys = [k for k, *_ in METRICS]
    keys += [k for k in ("peak temp", "final avg temp", "epochs",
                         "generator failures") if k in left or k in right]

    width = max(len(k) for k in keys) + 2
    print(f"{'metric':<{width}}{'static':>16}{'dynamic':>16}{'delta':>12}")
    print("-" * (width + 44))
    for key in keys:
        a, b = left.get(key), right.get(key)
        delta = "-"
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a:
            delta = f"{(b - a) / a * 100:+.1f}%"
        print(f"{key:<{width}}{fmt(a):>16}{fmt(b):>16}{delta:>12}")

    if args.ledger.is_file():
        ledger = json.loads(args.ledger.read_text())
        remapped = [a["id"] for a in ledger["apps"] if a.get("placed_epoch", 0) > 0]
        print(f"\napplications re-placed mid-run: {len(remapped)} {sorted(remapped)}")

    done_file = args.dynamic.parent / "epoch_traffic" / "completed_apps.json"
    if done_file.is_file():
        done = json.loads(done_file.read_text()).get("done", [])
        print(f"applications observed complete : {len(done)} {sorted(done)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
