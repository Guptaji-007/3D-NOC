#!/usr/bin/env python3
"""Aggregate compare_variants.sh output: every algorithm version vs static and
vs a reference version, paired by seed.

    python3 compare_variants.py variants/ [--reference prev]

For each metric and variant: the mean across seeds, the mean paired
difference against the static run of the same seed, and against the
reference variant of the same seed. '*' marks a difference that passes a
paired two-sided t-test at the 5 % level (|mean| > t(0.975, n-1) x standard
error; t = 2.776 for 5 seeds, 2.262 for 10); 'ns' does not. --test 2se uses
the older, looser rule |mean| > 2 x standard error.

Beyond Noxim's own report it adds, per dynamic variant:
  wall s        simulation wall-clock, i.e. the cost of re-mapping every epoch
  hotspot       hottest tile's dynamic energy / mean tile energy over the run,
                from the last runtime state (needs the router export in Noxim);
                lower = activity spread more evenly = fewer thermal hot spots
  placements / deferrals / fills / waits / gate fallbacks   from the generator's arming log
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from math import sqrt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_results import parse_log  # noqa: E402

METRICS = [
    ("received flits", "flits"),
    ("avg delay (cyc)", "avg delay"),
    ("max delay (cyc)", "max delay"),
    ("avg buffer wait (cyc)", "buffer wait"),
    ("avg throughput", "throughput"),
    ("total energy (J)", "energy"),
    ("avg dynamic power", "dyn power"),
    ("makespan (cyc)", "makespan"),
    ("peak tile power", "peak tile P"),
    ("peak region power", "peak region P"),
    ("peak hotspot ratio", "hotspot ratio"),
    ("peak temp (C)", "peak temp"),
    ("avg temp (C)", "avg temp"),
    ("hot reports", "reports >98C"),
    ("steady peak (C)", "steady peak"),
    ("steady avg (C)", "steady avg"),
    ("epoch peak (C)", "epoch peak"),
    ("epoch mean (C)", "epoch mean"),
    ("MTTF (years)", "MTTF years"),
    ("placements", "placed live"),
    ("TSV edges", "TSV edges"),
    ("node layer", "node layer"),
    ("TSV flits", "TSV flits"),
    ("TSV share (%)", "TSV share %"),
    ("TSV util (%)", "TSV util %"),
    ("wait mean (cyc)", "wait mean"),
    ("wait max (cyc)", "wait max"),
    ("map time (s)", "map time s"),
    ("wall s", "wall s"),
]


def extras(log: Path) -> dict:
    out = {}
    m = re.search(r"wall_seconds (\d+)", log.read_text(errors="replace"))
    if m:
        out["wall s"] = float(m.group(1))
    run = log.with_suffix("")          # seed_N.log -> seed_N/
    last = run / "last_state.json"
    try:
        state = json.loads(last.read_text()) if last.is_file() else {}
    except json.JSONDecodeError:
        # empty or cut short: the run was killed, or is still being copied
        print(f"warning: {last} is not valid JSON, hotspot skipped", file=sys.stderr)
        state = {}
    if state:
        routers = state.get("routers") or []
        e = [float(r["router_dyn"]) + float(r["core_dyn"]) for r in routers]
        if e and sum(e) > 0:
            out["hotspot"] = max(e) / (sum(e) / len(e))
    hot = run / "hotspot.json"
    if hot.is_file():
        h = json.loads(hot.read_text())
        for key in ("peak tile power", "peak region power", "peak hotspot ratio"):
            if isinstance(h.get(key), (int, float)):
                out[key] = h[key]
        for key, name in (("epoch peak temp", "epoch peak (C)"),
                          ("epoch mean temp", "epoch mean (C)"),
                          ("mttf (years)", "MTTF (years)")):
            if isinstance(h.get(key), (int, float)):
                out[name] = h[key]
    temp = run / "temperature.csv"
    if temp.is_file():
        rows = [l.split(",") for l in temp.read_text().splitlines()[1:] if l.strip()]
        if rows:
            out["peak temp (C)"] = max(float(r[1]) for r in rows)
            out["avg temp (C)"] = sum(float(r[2]) for r in rows) / len(rows)
            out["hot reports"] = float(sum(1 for r in rows if float(r[1]) > 98.0))
    paper = run / "paper.json"
    if paper.is_file():
        pm = json.loads(paper.read_text())
        for key, name in (("edges_on_tsv", "TSV edges"), ("avg_node_layer", "node layer"),
                          ("wait_mean", "wait mean (cyc)"), ("wait_max", "wait max (cyc)"),
                          ("mapper_seconds", "map time (s)")):
            if isinstance(pm.get(key), (int, float)):
                out[name] = float(pm[key])
    rt = run / "router_temp.txt"
    if rt.is_file():
        # runs shorter than one thermal period (10,000 cycles) make Noxim
        # divide by zero here and print nan: no steady-state value exists
        st = [t for t in steady_temps(rt) if t == t and abs(t) != float("inf")]
        if st:
            out["steady peak (C)"] = max(st)
            out["steady avg (C)"] = sum(st) / len(st)
    arming = run / "arming_log.jsonl"
    if arming.is_file():
        recs = [json.loads(l) for l in arming.read_text().splitlines() if l.strip()]
        out["placements"] = sum(len(r.get("placed", [])) for r in recs)
        out["deferrals"] = sum(len(r.get("deferred", [])) for r in recs)
        out["waits"] = sum(len(r.get("waiting", [])) for r in recs)
        out["fills"] = sum(len(r.get("filled", [])) for r in recs)
        out["gate fallbacks"] = sum(len(r.get("gate_fallback", [])) for r in recs)
    return out


def chip_dims(root: Path):
    """(x, y, z) of the chip a results folder was run on: dims.txt, written by
    compare_variants.sh, or else the DIMS environment variable (for folders
    made before dims.txt existed). None when neither is there."""
    f = root / "dims.txt"
    text = f.read_text().strip() if f.is_file() else os.environ.get("DIMS", "")
    try:
        x, y, z = (int(v) for v in text.split(","))
        return x, y, z
    except ValueError:
        return None


def tsv_util(m: dict, dims) -> float | None:
    """Mean TSV utilisation (%): the share of cycles an average TSV carries a
    flit, over the run's running time. A chip x*y*z has x*y*(z-1) vertical
    links, each two TSV channels (up and down), and a channel carries at most
    one flit per cycle."""
    if not dims or m.get("TSV flits") is None or not m.get("makespan (cyc)"):
        return None
    x, y, z = dims
    if z < 2 or m.get("layers") != z:      # report and chip size disagree
        return None
    return 100.0 * m["TSV flits"] / (2 * x * y * (z - 1) * m["makespan (cyc)"])


def load(root: Path) -> dict[str, dict[str, dict]]:
    """variant -> seed -> metrics"""
    data: dict[str, dict[str, dict]] = {}
    dims = chip_dims(root)
    for vdir in sorted(p for p in root.iterdir() if p.is_dir()):
        for log in sorted(vdir.glob("seed_*.log")):
            seed = log.stem.split("_")[1]
            m = parse_log(log)
            m.update(extras(log))
            u = tsv_util(m, dims)
            if u is not None:
                m["TSV util (%)"] = u
            data.setdefault(vdir.name, {})[seed] = m
    return data


# two-sided 95 % critical values of Student's t, by degrees of freedom
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365,
        8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160,
        14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
        20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
        26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042}
TEST = "t"   # set from --test


def critical(n: int) -> float:
    if TEST == "2se":
        return 2.0
    return T975.get(n - 1, 2.0)


def _paired_stats(a: dict, b: dict, key: str):
    """(seed-paired differences b - a, the a values) over seeds both have"""
    diffs, base = [], []
    for seed in sorted(set(a) & set(b)):
        x, y = a[seed].get(key), b[seed].get(key)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            diffs.append(y - x)
            base.append(x)
    return diffs, base


def _mark(diffs: list) -> tuple[float, str]:
    n = len(diffs)
    mean = sum(diffs) / n
    sd = sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1)) if n > 1 else 0.0
    se = sd / sqrt(n) if n > 1 else 0.0
    if n == 1:
        return mean, "1seed"  # one sample: no spread, so significance is undefined
    if mean == 0:
        return mean, "="
    if se == 0 or abs(mean) > critical(n) * se:
        return mean, "*"      # se == 0: the same non-zero difference in every seed
    return mean, "ns"


def paired_delta(a: dict, b: dict, key: str):
    """Mean paired difference in the metric's own unit (e.g. degrees C)."""
    diffs, _ = _paired_stats(a, b, key)
    return _mark(diffs) if diffs else None


# shown as differences in their own unit: a percentage of a Celsius
# temperature, or of a count that is often 0, would mean nothing
ABSOLUTE = {"peak temp (C)": " C", "avg temp (C)": " C", "hot reports": "",
            "TSV edges": "", "node layer": "",
            "TSV share (%)": " pp", "TSV util (%)": " pp",   # already %: percentage points
            "steady peak (C)": " C", "steady avg (C)": " C",
            "epoch peak (C)": " C", "epoch mean (C)": " C"}


def steady_temps(path: Path, gw: int = 16, gl: int = 8) -> list[float]:
    """Per-router steady-state temperatures (C) from Noxim's RouterTemp log:
    after the last '#Steady State Temp.' line, one 'XYz = [' block per layer
    of gl rows x (gw values + a 0 pad), then an all-zero pad row."""
    lines = path.read_text(errors="replace").splitlines()
    marks = [i for i, l in enumerate(lines) if l.startswith("#Steady State Temp")]
    if not marks:
        return []
    temps, rows, inside = [], 0, False
    for line in lines[marks[-1] + 1:]:
        if line.startswith("XY") and line.rstrip().endswith("["):
            inside, rows = True, 0
        elif inside and line.strip() == "]":
            inside = False
        elif inside and rows < gl:
            temps += [float(v) for v in line.split()[:gw]]
            rows += 1
    return temps


def cell(a: dict, b: dict, key: str) -> str:
    if key in ABSOLUTE:
        p = paired_delta(a, b, key)
        return "-" if p is None else f"{p[0]:+.2f}{ABSOLUTE[key]} {p[1]}"
    return fmt(paired(a, b, key))


def paired(a: dict, b: dict, key: str):
    diffs, base = _paired_stats(a, b, key)
    if not diffs or not any(base):
        return None
    n = len(diffs)
    mean = sum(diffs) / n
    pct = mean / (sum(base) / n) * 100
    sd = sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1)) if n > 1 else 0.0
    se = sd / sqrt(n) if n > 1 else 0.0
    if n == 1:
        sig = "1seed"  # one sample: no spread, so significance is undefined
    elif mean == 0:
        sig = "="
    elif n > 1 and (se == 0 or abs(mean) > critical(n) * se):
        sig = "*"      # se == 0: the same non-zero difference in every seed
    else:
        sig = "ns"
    return pct, sig


def fmt(p):
    return "-" if p is None else f"{p[0]:+.1f}% {p[1]}"


SIMPLE = [
    ("received flits", "delivered flits"),
    ("avg delay (cyc)", "avg delay (cyc)"),
    ("max delay (cyc)", "max delay (cyc)"),
    ("avg buffer wait (cyc)", "buffer wait (cyc)"),
    ("makespan (cyc)", "makespan (cyc)"),
    ("avg throughput", "throughput"),
    ("total energy (J)", "energy (J)"),
    ("avg dynamic power", "dynamic power"),
    ("peak tile power", "peak tile power"),
    ("peak region power", "peak region power"),
    ("peak hotspot ratio", "peak hotspot ratio"),
    ("placements", "apps placed live"),
    ("peak temp (C)", "peak temp (C)"),
    ("epoch peak (C)", "epoch peak temp (C)"),
    ("epoch mean (C)", "epoch mean temp (C)"),
    ("MTTF (years)", "MTTF (years)"),
    ("wait mean (cyc)", "wait mean (cyc)"),
    ("wait max (cyc)", "wait max (cyc)"),
    ("TSV edges", "TSV edges"),
    ("node layer", "node layer"),
    ("TSV flits", "TSV flits"),
    ("TSV share (%)", "TSV share (%)"),
    ("TSV util (%)", "TSV util (%)"),
    ("map time (s)", "map time (s)"),
]


def print_simple(static: dict, dyn: dict, heat: dict, seeds: int) -> None:
    """static | dynamic | dynamic + JIT + heat, and the three differences."""
    print(f"\n{seeds} seeds, paired by seed.  * = real effect "
          f"({_rule(seeds)}), ns = within noise, = identical\n")
    if seeds < 2:
        print("ONLY ONE SEED: differences are shown, but whether they are real "
              "cannot be judged.\nRun with 5 seeds before drawing conclusions.\n")
    head = (f"{'':<20}{'STATIC':>12}{'DYNAMIC':>12}{'DYN+HEAT':>12}"
            f"{'dyn vs static':>17}{'heat vs static':>17}{'heat vs dyn':>15}")
    print(head)
    print("-" * len(head))
    for key, label in SIMPLE:
        print(f"{label:<20}{_mean(static, key):>12}{_mean(dyn, key):>12}"
              f"{_mean(heat, key):>12}"
              f"{cell(static, dyn, key):>17}"
              f"{cell(static, heat, key):>17}"
              f"{cell(dyn, heat, key):>15}")
    print("\nDYNAMIC  = epoch regeneration, apps keep their static placement")
    print("DYN+HEAT = dynamic + just-in-time placement + heat term (beta = 1)")
    print("makespan = cycle the last flit arrived. If DYN+HEAT's latency gain comes with a")
    print("           much longer makespan, it was bought by spreading the work out, not")
    print("           by better placement. '-' means this Noxim build predates the metric.")
    print("hot spots, per epoch (temperature follows recent power), worst epoch reported:")
    print("  peak tile power    hottest single tile (J/cycle)")
    print("  peak region power  hottest tile + its lateral and vertical neighbours (J/cycle)")
    print("  peak hotspot ratio hottest tile / average tile, busy epochs only")
    print("  lower is better for all three")
    gate = paired(static, heat, "received flits")
    if gate and abs(gate[0]) > 5:
        print("\nWARNING: delivered volume differs from static by more than 5%; "
              "the other rows are not a fair comparison.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path, nargs="+",
                    help="one results folder, or several to pool their seeds "
                         "(each seed must appear in only one folder)")
    ap.add_argument("--reference", default="dynamic",
                    help="variant the others are compared against")
    ap.add_argument("--only",
                    help="comma-separated variants to show; with exactly two "
                         "(dynamic, dynamic+heat) the simple 3-column view is used")
    ap.add_argument("--test", choices=("t", "2se"), default="t",
                    help="significance rule: paired t-test at 5 %% (default) "
                         "or the older |mean| > 2 standard errors")
    ap.add_argument("--compact", action="store_true",
                    help="one row per variant, one column per metric (for sweeps)")
    ap.add_argument("--absolute", action="store_true",
                    help="one row per algorithm with its own values (no differences)")
    args = ap.parse_args()
    global TEST
    TEST = args.test

    data: dict = {}
    for root in args.root:
        for name, runs in load(root).items():
            clash = set(runs) & set(data.get(name, {}))
            if clash:
                print(f"seed(s) {sorted(clash)} of '{name}' appear in more than one "
                      "folder; pool only runs made with different seeds")
                return 1
            data.setdefault(name, {}).update(runs)
    if len(args.root) > 1:
        # pooled: keep only versions present in every folder
        common = set.intersection(*(set(load(r)) for r in args.root))
        data = {n: v for n, v in data.items() if n in common}
        print(f"pooled {len(args.root)} folders: {', '.join(str(r) for r in args.root)}")
    static = data.pop("static", {})
    # list versions in the order of the variants file the comparison used
    vfile = args.root[0] / "variants.txt"
    if vfile.is_file():
        order = [l.split()[0] for l in vfile.read_text().splitlines() if l.split()]
        data = {n: data[n] for n in sorted(data, key=lambda n: (
            order.index(n) if n in order else len(order), n))}
    if args.only:
        keep = [v.strip() for v in args.only.split(",")]
        missing = [v for v in keep if v not in data]
        if missing:
            print(f"no results for {missing}; have {sorted(data)}")
            return 1
        data = {v: data[v] for v in keep}
    if args.absolute:
        return print_absolute(static, data)
    if args.compact:
        return print_compact(static, data, args.reference)
    if len(data) == 2:
        dyn_name, heat_name = list(data)
        print_simple(static, data[dyn_name], data[heat_name], len(static))
        return 0
    if args.reference not in data and "prev" in data:
        args.reference = "prev"
    ref = data.get(args.reference, {})
    names = ([args.reference] if args.reference in data else []) + \
        [n for n in data if n != args.reference]
    seeds = len(static)
    print(f"\n{seeds} seeds; each cell: mean | vs static | vs {args.reference}\n")

    width = 14
    print(f"{'':<14}" + "".join(f"{n:>{width * 2}}" for n in names))
    for key, label in METRICS:
        print(f"\n{label:<14}" + "".join(
            f"{_mean(data[n], key):>{width * 2}}" for n in names))
        print(f"{'  vs static':<14}" + "".join(
            f"{cell(static, data[n], key):>{width * 2}}" for n in names))
        print(f"{'  vs ' + args.reference:<14}" + "".join(
            f"{('-' if n == args.reference else cell(ref, data[n], key)):>{width * 2}}"
            for n in names))

    print(f"\n{'loop activity (mean per run)':<30}")
    for key in ("placements", "deferrals", "fills", "waits", "gate fallbacks"):
        print(f"{key:<14}" + "".join(f"{_mean(data[n], key):>{width * 2}}" for n in names))

    print(f"\n  * = real effect: {_rule(seeds)}"
          "\n ns = not separable from seed-to-seed noise"
          "\n  = = identical in every seed")
    gate = [n for n in names
            if (p := paired(static, data[n], "received flits")) and abs(p[0]) > 5]
    if gate:
        print(f"\nWARNING: delivered volume differs from static by more than 5% for "
              f"{gate}; their latency/energy rows are not a fair comparison.")
    return 0


COMPACT = [("received flits", "flits"), ("avg delay (cyc)", "avg delay"),
           ("max delay (cyc)", "max delay"), ("avg buffer wait (cyc)", "buffer"),
           ("makespan (cyc)", "makespan"), ("peak region power", "region P"),
           ("peak tile power", "tile P"), ("total energy (J)", "energy"),
           ("peak temp (C)", "peak temp"), ("avg temp (C)", "avg temp"),
           ("steady peak (C)", "st. peak"), ("steady avg (C)", "st. avg"),
           ("epoch peak (C)", "ep. peak"), ("epoch mean (C)", "ep. mean"),
           ("MTTF (years)", "MTTF"),
           ("wait mean (cyc)", "wait mean"), ("TSV edges", "TSV edges"),
           ("node layer", "node layer"), ("TSV share (%)", "TSV share"),
           ("TSV util (%)", "TSV util")]

# --absolute: every algorithm's own value (mean over seeds), no differences
ABS_COLS = [("makespan (cyc)", "run time", "{:.0f}"), ("avg delay (cyc)", "avg delay", "{:.2f}"),
            ("max delay (cyc)", "max delay", "{:.0f}"), ("total energy (J)", "energy J", "{:.4g}"),
            ("epoch peak (C)", "peak C", "{:.2f}"), ("epoch mean (C)", "mean C", "{:.2f}"),
            ("MTTF (years)", "MTTF y", "{:.2f}"), ("wait mean (cyc)", "wait", "{:.1f}"),
            ("received flits", "flits", "{:.0f}"), ("TSV edges", "TSV edges", "{:.3f}"),
            ("node layer", "node layer", "{:.3f}"), ("TSV flits", "TSV flits", "{:.0f}"),
            ("TSV share (%)", "TSV share%", "{:.2f}"), ("TSV util (%)", "TSV util%", "{:.3f}")]


def print_absolute(static: dict, data: dict) -> int:
    """Rows = algorithms (static first), columns = each metric's own value."""
    rows = [("static", static)] + [(n, r) for n, r in data.items()]
    seeds = len(static)
    print(f"\n{seeds} seed{'s' if seeds != 1 else ''}; each cell = the algorithm's own value"
          f"{' (mean over seeds)' if seeds > 1 else ''}; '-' = not measured for it")
    print(f"{'':<20}" + "".join(f"{label:>12}" for _, label, _ in ABS_COLS))
    for name, runs in rows:
        cells = []
        for key, _, f in ABS_COLS:
            vals = [m[key] for m in runs.values() if isinstance(m.get(key), (int, float))]
            cells.append(f.format(sum(vals) / len(vals)) if vals else "-")
        print(f"{name:<20}" + "".join(f"{c:>12}" for c in cells))
    print("run time = cycle the last packet arrived; peak/mean C = per-epoch temperature; "
          "TSV edges = share of application edges on vertically adjacent cores (PAIR's "
          "metric); TSV flits = flits that crossed a TSV; TSV share = TSV crossings / all "
          "router-to-router hops; TSV util = share of cycles an average TSV channel carries a flit")
    return 0


def print_compact(static: dict, data: dict, reference: str) -> int:
    """Rows = variants, columns = metrics; one block per comparison."""
    seeds = len(static)
    print(f"\n{seeds} seeds; each cell = mean paired difference, * = {_rule(seeds)}")
    blocks = [(reference, data.get(reference, {})), ("static", static)]
    # temperature columns only when the runs reached a thermal report
    have = {k for runs in data.values() for m in runs.values() for k in m}
    cols = [(k, l) for k, l in COMPACT if k not in ABSOLUTE or k in have]
    for ref_name, ref in blocks:
        if not ref:
            continue
        rows = [n for n in data if n != ref_name]
        print(f"\nvs {ref_name}")
        tests = stars = 0
        table = []
        for n in rows:
            cells = []
            for key, _ in cols:
                p = paired_delta(ref, data[n], key) if key in ABSOLUTE else paired(ref, data[n], key)
                cells.append(cell(ref, data[n], key))
                if p and p[1] in ("*", "ns"):
                    tests += 1
                    stars += p[1] == "*"
            table.append((n, cells))
        # 12 wide as before, wider only where a cell would not fit
        widths = [max([12] + [len(c) + 1 for _, cs in table for c in cs[i:i + 1]])
                  for i in range(len(cols))]
        print(f"{'':<10}" + "".join(f"{label:>{w}}" for (_, label), w in zip(cols, widths)))
        for n, cells in table:
            print(f"{n:<10}" + "".join(f"{c:>{w}}" for c, w in zip(cells, widths)))
        if tests:
            print(f"  {stars} of {tests} differences marked *; about {0.05 * tests:.1f} "
                  "would be marked * by chance alone (5 % each), so a lone * that does not "
                  "fit a trend across settings is weak evidence")
    gate = [n for n in data
            if (p := paired(static, data[n], "received flits")) and abs(p[0]) > 5]
    if gate:
        print(f"\nWARNING: delivered volume differs from static by more than 5% for {gate}")
    return 0


def _rule(seeds: int) -> str:
    if TEST == "2se":
        return "paired difference > 2 standard errors"
    return (f"paired t-test, 5 % level (|mean diff| > {critical(seeds):.3f} "
            f"standard errors, {seeds} seeds)")


def _mean(runs: dict, key: str) -> str:
    vals = [m[key] for m in runs.values() if isinstance(m.get(key), (int, float))]
    return f"{sum(vals) / len(vals):.4g}" if vals else "-"


if __name__ == "__main__":
    raise SystemExit(main())
