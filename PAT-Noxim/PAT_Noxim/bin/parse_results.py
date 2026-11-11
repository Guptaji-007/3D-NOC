#!/usr/bin/env python3
"""Compare a static Noxim run against a dynamic (epoch + re-mapping) run.

    python3 parse_results.py static.log dynamic.log [options]

Groups every metric Noxim reports, plus temperature and dynamic-loop
statistics. Metrics are ordered so the ones that decide whether the
comparison is even valid come first.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
from pathlib import Path

# (label, regex, cast). Each captures one numeric field from the run log.
GROUPS: list[tuple[str, list[tuple[str, str, type]]]] = [
    ("VALIDITY GATE — must match, or nothing below is comparable", [
        ("cycles executed",        r"\(\s*(\d+)\s+cycles executed\)",               int),
        ("received packets",       r"Total received packets\s*:\s*([\d.eE+-]+)",    float),
        ("received header flits",  r"Total received Header flits\s*:\s*([\d.eE+-]+)", float),
        ("received flits",         r"Total received flits\s*:\s*([\d.eE+-]+)",      float),
    ]),
    ("LATENCY", [
        ("avg delay (cyc)",        r"Global average delay\s*:\s*([\d.eE+-]+)",      float),
        ("max delay (cyc)",        r"Max delay\s*:\s*([\d.eE+-]+)",                 float),
        ("avg buffer wait (cyc)",  r"Avg waiting time in each buffer:\s*([\d.eE+-]+)", float),
        ("makespan (cyc)",         r"Last flit received at\s*:\s*([\d.eE+-]+)",   float),
    ]),
    ("THROUGHPUT", [
        ("avg throughput",         r"Global average throughput\s*:\s*([\d.eE+-]+)", float),
        ("throughput / IP",        r"Throughput\s*:\s*([\d.eE+-]+)",                float),
    ]),
    ("ENERGY", [
        ("total energy (J)",       r"Total energy\s*:\s*([\d.eE+-]+)",              float),
        ("cores energy (J)",       r"Cores energy\s*:\s*([\d.eE+-]+)",              float),
        ("routers energy (J)",     r"Routers energy\s*:\s*([\d.eE+-]+)",            float),
    ]),
    ("POWER", [
        ("avg power (J/cyc)",      r"\+ Avg power\s*:\s*([\d.eE+-]+)",              float),
        ("avg cores power",        r"Avg cores power\s*:\s*([\d.eE+-]+)",           float),
        ("avg routers power",      r"Avg routers power\s*:\s*([\d.eE+-]+)",         float),
        ("power per router",       r"Avg power per router\s*:\s*([\d.eE+-]+)",      float),
        ("static power",           r"Static power\s*:\s*([\d.eE+-]+)",              float),
        ("avg dynamic power",      r"Avg dynamic power\s*:\s*([\d.eE+-]+)",         float),
    ]),
    ("AREA — control: identical chip, so these MUST be 0%", [
        ("total area (um^2)",      r"Total area\s*:\s*([\d.eE+-]+)",                float),
        ("area per core",          r"Area per core\s*:\s*([\d.eE+-]+)",             float),
        ("area per router",        r"\+ Area per router\s*:\s*([\d.eE+-]+)",        float),
    ]),
]


def parse_log(path: Path) -> dict:
    text = path.read_text(errors="replace")
    out: dict[str, object] = {}
    for _, metrics in GROUPS:
        for label, pattern, cast in metrics:
            m = re.search(pattern, text)
            try:
                out[label] = cast(m.group(1)) if m else None
            except ValueError:
                # Noxim prints "-nan" (0/0) for an average with nothing to
                # average; the pattern then captures just "-". Missing, not 0.
                out[label] = None

    out.update(tsv_use(text))

    # dynamic-loop activity
    out["epoch reloads"] = len(re.findall(r"Reloaded traffic epoch", text))
    out["generator failures"] = len(re.findall(r"Traffic generator failed", text))
    out["table kept (no regen)"] = len(re.findall(r"keeping current table", text))
    out["workload completed early"] = len(re.findall(r"Workload complete at cycle", text))
    return out


def tsv_use(text: str) -> dict:
    """TSV (vertical link) use, from Noxim's end-of-run report.

    Noxim prints, for every input port p of the routers and every layer, how
    many flits the routers accepted on it ("Layer Routed flits[p]": p = 0-3
    north/east/south/west, 4 up, 5 down, 6 local). A flit accepted on port 4
    or 5 has just crossed a vertical link, i.e. a TSV, so
        TSV flits      = flits accepted on ports 4 and 5 (every TSV crossing)
        TSV share (%)  = TSV flits / flits accepted on ports 0-5
                         (vertical hops as a share of all router-to-router hops)
    The layer count is the number of values on a line. TSV utilisation needs
    the chip's width and length as well, so compare_variants.load adds it."""
    ports = {int(p): [int(v) for v in vals.split()]
             for p, vals in re.findall(r"Layer Routed flits\[(\d)\]\s*:([^\n]*)", text)}
    if not all(p in ports for p in range(6)):
        return {}                                   # a report without the counters
    tsv = sum(ports[4]) + sum(ports[5])
    hops = sum(sum(ports[p]) for p in range(6))
    return {"TSV flits": float(tsv),
            "TSV share (%)": 100.0 * tsv / hops if hops else None,
            "layers": len(ports[4])}


def parse_temperature(path: Path | None) -> dict:
    out = {"peak temp (C)": None, "final avg temp (C)": None, "temp samples": None}
    if not path or not path.is_file():
        return out
    peak = last = None
    n = 0
    for line in path.read_text().splitlines()[1:]:
        f = line.split(",")
        if len(f) < 3:
            continue
        try:
            mx, avg = float(f[1]), float(f[2])
        except ValueError:
            continue
        peak = mx if peak is None else max(peak, mx)
        last = avg
        n += 1
    return {"peak temp (C)": peak, "final avg temp (C)": last, "temp samples": n}


def dynamic_extras(bin_dir: Path) -> dict:
    """Facts only the dynamic run produces."""
    out: dict[str, object] = {}
    ed = bin_dir / "epoch_traffic"
    done_file = ed / "completed_apps.json"
    if done_file.is_file():
        st = json.loads(done_file.read_text())
        out["applications completed"] = len(st.get("done", []))
        armed = {int(k): int(v) for k, v in st.get("armed", {}).items()}
        out["total armed cycles"] = sum(armed.values())
    tables = glob.glob(str(ed / "traffic_epoch_*.txt"))
    out["traffic tables generated"] = len(tables) if tables else None
    ledger = bin_dir / "task_ledger.json"
    if ledger.is_file():
        apps = json.loads(ledger.read_text()).get("apps", [])
        out["apps re-placed mid-run"] = sum(
            1 for a in apps if int(a.get("placed_epoch", 0)) > 0)
    return out


def fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.4g}"
    return f"{v:,}"


def delta(a, b) -> str:
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return "-"
    if a == 0:
        return "-" if b == 0 else "n/a"
    return f"{(b - a) / a * 100:+.1f}%"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("static", type=Path)
    ap.add_argument("dynamic", type=Path)
    ap.add_argument("--static-temp", type=Path)
    ap.add_argument("--dynamic-temp", type=Path)
    ap.add_argument("--bin-dir", type=Path, default=Path("."))
    ap.add_argument("--json", type=Path,
                    help="also dump the parsed metrics as JSON, for aggregating "
                         "several seeded repetitions")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the table (useful when sweeping seeds)")
    ap.add_argument("--volume-tolerance", type=float, default=5.0,
                    help="percent difference in delivered flits above which the "
                         "comparison is declared invalid")
    args = ap.parse_args()

    left = parse_log(args.static)
    right = parse_log(args.dynamic)
    left.update(parse_temperature(args.static_temp))
    right.update(parse_temperature(args.dynamic_temp))

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"static": left, "dynamic": right},
                                        indent=2), encoding="utf-8")
    if args.quiet:
        return 0

    width = 34
    print(f"\n{'':<{width}}{'STATIC':>16}{'DYNAMIC':>16}{'DELTA':>12}")

    def row(label):
        a, b = left.get(label), right.get(label)
        print(f"{label:<{width}}{fmt(a):>16}{fmt(b):>16}{delta(a, b):>12}")

    for title, metrics in GROUPS:
        print(f"\n-- {title} " + "-" * max(0, 74 - len(title)))
        for label, _, _ in metrics:
            row(label)

    print(f"\n-- THERMAL " + "-" * 64)
    for label in ("peak temp (C)", "final avg temp (C)", "temp samples"):
        row(label)

    print(f"\n-- DYNAMIC LOOP ACTIVITY (dynamic run only) " + "-" * 31)
    for label in ("epoch reloads", "generator failures", "table kept (no regen)",
                  "workload completed early"):
        print(f"{label:<{width}}{fmt(left.get(label)):>16}{fmt(right.get(label)):>16}"
              f"{'':>12}")
    for label, value in dynamic_extras(args.bin_dir.resolve()).items():
        print(f"{label:<{width}}{'-':>16}{fmt(value):>16}{'':>12}")

    # ---------------- validity verdict ----------------------------------
    print("\n" + "=" * 78)
    sf, df = left.get("received flits"), right.get("received flits")
    if isinstance(sf, (int, float)) and isinstance(df, (int, float)) and sf:
        gap = abs(df - sf) / sf * 100
        if gap <= args.volume_tolerance:
            print(f"VALID: delivered volume differs by {gap:.1f}% "
                  f"(<= {args.volume_tolerance}%). Both runs moved the same work,")
            print("so the latency / energy / thermal rows below are a fair comparison.")
        else:
            print(f"NOT COMPARABLE: delivered volume differs by {gap:.1f}% "
                  f"(> {args.volume_tolerance}%).")
            print("The two runs did not move the same amount of data, so every")
            print("latency, throughput and energy difference is mostly explained by")
            print("that, not by the scheduling approach. Fix the volume mismatch")
            print("before drawing conclusions from any other row.")
    else:
        print("Could not read delivered volume from one of the logs.")

    sa, da = left.get("total area (um^2)"), right.get("total area (um^2)")
    if isinstance(sa, (int, float)) and isinstance(da, (int, float)) and sa != da:
        print(f"\nWARNING: chip area differs ({sa} vs {da}). Same mesh should give")
        print("identical area - check that both runs used the same -dimx/-dimy/-dimz.")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
