#!/usr/bin/env python3
"""Phase 1 audit: every value in the results table, checked a second way.

    python3 audit_values.py <results dir> [--temp-log static_temps.txt]
                            [--report audit_report.txt]

<results dir> is what compare_variants.sh writes (OUT_DIR), run with
KEEP_FULL=1 or more so that at least one seed of every version kept all its
files in <version>/seed_<s>/full/.

Each check derives a value independently of the code that produced it and
requires the two to agree:

  V0  static in epoch mode gives the same result as plain static (all metrics)
  V1  dynamic runs really re-mapped (reloads > 0), every run finished
  V2  heat / congestion the mapper received  ==  recomputed from Noxim's raw
      per-tile energy counters
  V3  per-tile energy export  ==  Noxim's own end-of-run power and energy
  V4  makespan  ==  latest last-flit cycle over all flows in the state files
  V5  peak tile / region power  ==  recomputed from the per-epoch states;
      with -epoch_temp also epoch peak / mean temperature and the MTTF
      (reliability.py on the temperatures read here, not epoch_hotspot's)
  V6  every cell of the comparison table  ==  recomputed from the raw logs
      (own parser, own statistics), plus one cell worked out step by step
  V7  existing measurement / whole-run test suites pass on the kept runs
  V8  (with --temp-log) does the static TEMP_THRESHOLD ever block a tile?
  V9  (with arrival times) no application starts before it arrives: every
      run's metrics, and every edge of every ledger a kept run used, against
      the arrivals file saved with the results

Exit status 0 when every check passes.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reliability import system_mttf  # noqa: E402

HERE = Path(__file__).resolve().parent
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365,
        8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160,
        14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
        20: 2.086}


class Audit:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []   # (id, status, text)
        self.lines: list[str] = []

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def result(self, cid: str, ok: bool | None, text: str, detail: str = "") -> None:
        status = {True: "PASS", False: "FAIL", None: "INFO"}[ok]
        self.say(f"  [{status}] {cid} {text}")
        for line in str(detail).splitlines()[:8]:
            if line:
                self.say(f"         {line}")
        self.rows.append((cid, status, text))


# ---------------------------------------------------------------- inputs
LOG_LABELS = {                     # label in Noxim's report -> table metric
    "Total received flits": "flits",
    "Global average delay": "avg delay",
    "Max delay": "max delay",
    "Avg waiting time in each buffer": "buffer wait",
    "Last flit received at": "makespan",
    "Global average throughput": "throughput",
    "Total energy": "energy",
    "Cores energy": "cores energy",
    "Routers energy": "routers energy",
    "Avg dynamic power": "dyn power",
}
NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def read_log(path: Path) -> dict:
    """Noxim's end-of-run report, parsed line by line (not by the regexes the
    comparison script uses): the label is the text before the first ':', the
    value the first number after it. First occurrence wins."""
    out: dict = {}
    text = path.read_text(errors="replace")
    for line in text.splitlines():
        if ":" not in line:
            continue
        label, _, rest = line.partition(":")
        label = label.strip().lstrip("+").strip()
        key = LOG_LABELS.get(label)
        if key and key not in out:
            m = NUM.search(rest)
            if m:
                out[key] = float(m.group(0))
    m = re.search(r"Now running for (\d+) cycles", text)
    out["sim"] = int(m.group(1)) if m else None
    out["reloads"] = text.count("Reloaded traffic epoch")
    out["completed"] = "Noxim simulation completed" in text
    return out


def epoch_states(d: Path) -> list[dict]:
    found = []
    for p in d.glob("runtime_state_epoch_*.json"):
        m = re.search(r"_(\d+)\.json$", p.name)
        found.append((int(m.group(1)), p))
    return [dict(json.loads(p.read_text()), _n=n) for n, p in sorted(found)]


def energies(state: dict, which: str) -> dict[int, float]:
    if which == "heat":
        return {int(r["node"]): float(r["router_dyn"]) + float(r["core_dyn"])
                for r in state.get("routers") or []}
    return {int(r["node"]): float(r["router_dyn"]) for r in state.get("routers") or []}


def resume_values(path: Path, tag: str) -> dict[int, float]:
    out = {}
    for line in path.read_text().splitlines():
        f = line.split()
        if len(f) >= 3 and f[0] == tag:
            out[int(f[1])] = float(f[2])
    return out


def kept_runs(root: Path) -> list[tuple[str, str, Path]]:
    return sorted((p.parent.parent.name, p.parent.name, p)
                  for p in root.glob("*/seed_*/full") if p.is_dir())


# ---------------------------------------------------------------- checks
def check_v0(a: Audit, root: Path) -> None:
    plain = root / "static_plain_check.log"
    logs = sorted((root / "static").glob("seed_*.log"))
    if not plain.is_file() or not logs:
        a.result("V0", None, "static plain-vs-epoch check not available (no static_plain_check.log)")
        return
    x, y = read_log(logs[0]), read_log(plain)
    keys = [k for k in LOG_LABELS.values() if k in x or k in y]
    diff = [f"{k}: epoch mode {x.get(k)} vs plain {y.get(k)}" for k in keys if x.get(k) != y.get(k)]
    a.result("V0", not diff, f"static run in epoch mode == plain static run "
             f"({len(keys)} metrics, {logs[0].stem})", "\n".join(diff))


def check_v1(a: Audit, root: Path) -> None:
    bad, n = [], 0
    for vdir in sorted(p for p in root.iterdir() if p.is_dir()):
        for log in sorted(vdir.glob("seed_*.log")):
            n += 1
            r = read_log(log)
            if not r["completed"]:
                bad.append(f"{vdir.name}/{log.name}: Noxim did not finish")
            if not vdir.name.startswith("static") and r["reloads"] == 0:
                bad.append(f"{vdir.name}/{log.name}: 0 reloads - the run never re-mapped")
    a.result("V1", not bad and n > 0,
             f"every run finished and every dynamic run re-mapped ({n} runs)", "\n".join(bad))


def ema_series(states: list[dict], resumed: set[int], which: str, s: float) -> dict[int, dict]:
    """The smoothed per-tile value the generator should have produced at each
    epoch it ran: delta = this state - the previous state (clamped at 0),
    value = s*delta + (1-s)*value_before, updated only at epochs where the
    generator reached the mapper (a resume file exists), then / max."""
    out, prev_state, ema = {}, None, {}
    for st in states:
        now = energies(st, which)
        if not now:
            continue
        before = energies(prev_state, which) if prev_state else {}
        if st["_n"] in resumed:
            new = {}
            for node, v in now.items():
                delta = max(0.0, v - before.get(node, 0.0))
                new[node] = s * delta + (1 - s) * ema.get(node, delta)
            ema = new
            top = max(ema.values()) if ema else 0.0
            out[st["_n"]] = {k: (v / top if top > 0 else 0.0) for k, v in ema.items()}
        prev_state = st
    return out


def check_v2(a: Audit, runs, smoothing: float) -> None:
    worst = {"H": 0.0, "C": 0.0}
    count = {"H": 0, "C": 0}
    where = {"H": "", "C": ""}
    prec = 0.0
    for name, seed, d in runs:
        ep = d / "epoch_traffic"
        resumes = {int(re.search(r"_(\d+)\.txt$", p.name).group(1)): p
                   for p in ep.glob("resume_epoch_*.txt")}
        if not resumes:
            continue
        states = epoch_states(ep)
        for tag, which in (("H", "heat"), ("C", "congestion")):
            have = {n: resume_values(p, tag) for n, p in resumes.items()}
            have = {n: v for n, v in have.items() if v}
            if not have:
                continue
            want = ema_series(states, set(have), which, smoothing)
            for n, vals in have.items():
                for node, v in vals.items():
                    err = abs(v - want.get(n, {}).get(node, 0.0))
                    count[tag] += 1
                    if err > worst[tag]:
                        worst[tag], where[tag] = err, f"{name}/{seed} epoch {n} node {node}"
        # precision of the exported counters (printed to 6 significant digits):
        # carry the worst-case rounding of every counter through the same
        # pipeline as ema_series (delta, smoothing, / hottest), at the epochs
        # the mapper was called, giving the largest error rounding can put
        # into a heat value the mapper received (0..1 scale, the gate's).
        # Measuring it against a single epoch's delta instead overstates it
        # for quiet epochs late in a long run, which smoothing damps.
        used = {n for n, p in resumes.items() if resume_values(p, "H")}
        ema, rerr, prev = {}, {}, None
        for st in states:
            now = energies(st, "heat")
            if not now:
                continue
            before = energies(prev, "heat") if prev else {}
            if st["_n"] in used:
                new_v, new_e = {}, {}
                for node, v in now.items():
                    b = before.get(node, 0.0)
                    delta = max(0.0, v - b)
                    d_err = 0.5e-5 * (abs(v) + abs(b))
                    new_v[node] = smoothing * delta + (1 - smoothing) * ema.get(node, delta)
                    new_e[node] = smoothing * d_err + (1 - smoothing) * rerr.get(node, d_err)
                ema, rerr = new_v, new_e
                top_node = max(ema, key=ema.get) if ema else None
                top = ema.get(top_node, 0.0)
                if top > 0:
                    prec = max(prec, max((e + rerr[top_node] * ema[n] / top) / top
                                         for n, e in rerr.items()))
            prev = st
    for tag, label in (("H", "heat"), ("C", "congestion")):
        if count[tag] == 0:
            a.result(f"V2{tag}", None, f"no {label} values to check (no new-generator run kept)")
        else:
            a.result(f"V2{tag}", worst[tag] <= 1e-5,
                     f"{label} the mapper received == recomputed from raw energy counters "
                     f"({count[tag]} values, max error {worst[tag]:.1e})",
                     f"worst at {where[tag]} - if every value is off, check that the "
                     f"runs used no heat spreading (MAPPER_HEAT_LATERAL/VERTICAL)"
                     if worst[tag] > 1e-5 else "")
    if prec:
        a.result("V2p", None if prec < 0.01 else False,
                 f"counter precision: rounding in the state files can move a heat value "
                 f"the mapper received (0..1) by at most {prec:.4f}")


def check_v3(a: Audit, runs) -> None:
    bad, n, static_r, static_c = [], 0, {}, {}
    for name, seed, d in runs:
        final = d / "epoch_traffic" / "runtime_state_final.json"
        log = read_log(d / "epoch_run.log")
        if not final.is_file():
            bad.append(f"{name}/{seed}: no runtime_state_final.json (rebuild Noxim)")
            continue
        st = json.loads(final.read_text())
        rd = sum(energies(st, "congestion").values())
        cd = sum(energies(st, "heat").values()) - rd
        tiles = len(st.get("routers") or [])
        sim = log.get("sim")
        if not (tiles and sim and all(k in log for k in
                                      ("dyn power", "routers energy", "cores energy"))):
            bad.append(f"{name}/{seed}: incomplete log or state")
            continue
        n += 1
        want = rd / (tiles * sim)
        if abs(want - log["dyn power"]) > 1e-4 * abs(log["dyn power"]):
            bad.append(f"{name}/{seed}: sum(router_dyn)/(tiles*sim) = {want:.6g} "
                       f"but Noxim reports avg dynamic power {log['dyn power']:.6g}")
        if rd > log["routers energy"] * (1 + 1e-5) or cd > log["cores energy"] * (1 + 1e-5):
            bad.append(f"{name}/{seed}: per-tile dynamic energy exceeds Noxim's total")
        static_r[(name, seed)] = (log["routers energy"] - rd, log["routers energy"], sim)
        static_c[(name, seed)] = (log["cores energy"] - cd, log["cores energy"], sim)
    a.result("V3a", not bad and n > 0,
             f"per-tile router energy reproduces Noxim's 'Avg dynamic power' ({n} runs)",
             "\n".join(bad))
    # what is left after removing dynamic energy is static energy, which does
    # not depend on traffic: it must be the same in every run of equal length
    # (until Noxim's first temperature update changes leakage, at 10,000 cycles)
    for cid, part, vals in (("V3b", "router", static_r), ("V3c", "core", static_c)):
        if len(vals) < 2:
            continue
        sims = {v[2] for v in vals.values()}
        rest = [v[0] for v in vals.values()]
        scale = max(v[1] for v in vals.values())
        spread = (max(rest) - min(rest)) / scale if scale else 0.0
        if len(sims) == 1 and next(iter(sims)) < 10000:
            a.result(cid, spread <= 2e-5,
                     f"Noxim's {part} energy minus our per-tile {part} energy is the same "
                     f"static energy in all {len(vals)} runs (spread {spread:.1e} of total)")
        else:
            a.result(cid, None, f"{part} static energy differs by {spread:.1e} of total "
                     f"(expected: runs longer than 10,000 cycles have temperature-dependent leakage)")


def check_v4(a: Audit, runs) -> None:
    bad, info, n = [], [], 0
    for name, seed, d in runs:
        ep = d / "epoch_traffic"
        log = read_log(d / "epoch_run.log")
        files = sorted(ep.glob("runtime_state_epoch_*.json")) + \
            ([ep / "runtime_state_final.json"] if (ep / "runtime_state_final.json").is_file() else [])
        last = -1.0
        for p in files:
            for f in json.loads(p.read_text()).get("flows", []):
                last = max(last, float(f.get("last_flit_cycle", -1)))
        if "makespan" not in log:
            bad.append(f"{name}/{seed}: no 'Last flit received at' line (old Noxim)")
            continue
        n += 1
        if log["makespan"] + 0.5 < last:
            bad.append(f"{name}/{seed}: makespan {log['makespan']:g} is earlier than a "
                       f"flow's last flit {last:g}")
        elif log["makespan"] > last + 0.5:
            info.append(f"{name}/{seed}: makespan {log['makespan']:g}, latest flow in the "
                        f"state files {last:g} (the last flit came from a flow already "
                        f"removed from the table)")
    a.result("V4", not bad and n > 0,
             f"makespan == latest last-flit cycle over all flows in the state files "
             f"({n - len(info)}/{n} exactly equal)", "\n".join(bad + info))


def neighbours(n: int, gw: int, gl: int, gh: int):
    x, y, z = n % gw, (n // gw) % gl, n // (gw * gl)
    for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
        a, b, c = x + dx, y + dy, z + dz
        if 0 <= a < gw and 0 <= b < gl and 0 <= c < gh:
            yield a + b * gw + c * gw * gl


def check_v5(a: Audit, runs, dims) -> None:
    gw, gl, gh = dims
    bad, n, tails, n_temp = [], 0, [], 0
    for name, seed, d in runs:
        ep = d / "epoch_traffic"
        hj = d.parent / "hotspot.json"
        if not hj.is_file():
            continue
        saved = json.loads(hj.read_text())
        prev, prev_cycle, tile, region = {}, 0, 0.0, 0.0
        temps = []                 # (per-tile C in node order, cycles)
        for st in epoch_states(ep):
            cum = energies(st, "heat")
            if not cum:
                continue
            cycles = st["cycle"] - prev_cycle
            if cycles > 0:
                p = {k: max(0.0, v - prev.get(k, 0.0)) / cycles for k, v in cum.items()}
                tile = max(tile, max(p.values()))
                region = max(region, max(v + sum(p.get(m, 0.0) for m in neighbours(k, gw, gl, gh))
                                         for k, v in p.items()))
                rs = st.get("routers") or []
                if rs and all("temp_c" in r for r in rs):
                    by_node = {int(r["node"]): float(r["temp_c"]) for r in rs}
                    temps.append(([by_node[k] for k in sorted(by_node)], cycles))
            prev, prev_cycle = cum, st["cycle"]
        n += 1
        mine_all = [("peak tile power", tile), ("peak region power", region)]
        if temps:
            mine_all.append(("epoch peak temp", max(max(t) for t, _ in temps)))
            mine_all.append(("epoch mean temp", sum(sum(t) / len(t) * c for t, c in temps)
                             / sum(c for _, c in temps)))
            mine_all += list(system_mttf(temps).items())
            n_temp += 1
        for key, mine in mine_all:
            theirs = saved.get(key)
            if not isinstance(theirs, (int, float)) or abs(mine - theirs) > 1e-9 * max(abs(mine), 1e-300):
                bad.append(f"{name}/{seed} {key}: recomputed {mine:.6g}, table uses {theirs}")
        final = ep / "runtime_state_final.json"
        if final.is_file() and prev:
            tot = sum(energies(json.loads(final.read_text()), "heat").values())
            if tot > 0:
                tails.append((tot - sum(prev.values())) / tot)
    a.result("V5", not bad and n > 0,
             f"peak tile and peak region power == independent recomputation ({n} runs"
             + (f"; epoch temperature and MTTF too, {n_temp} runs)" if n_temp else ")"),
             "\n".join(bad))
    if tails:
        a.result("V5t", None, f"activity after the last epoch boundary (not in the hot-spot "
                 f"metrics): at most {max(tails) * 100:.2f} % of a run's dynamic energy")


def stats(xs: list[float]) -> tuple[float, float, float]:
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    return m, sd, sd / math.sqrt(n) if n > 1 else 0.0


def tsv_from_log(path: Path, makespan, dims) -> dict:
    """TSV use, recomputed without parse_results.tsv_use: line by line, the
    input port read from the '[p]' in the label (4 up and 5 down are the
    vertical links, 0-5 all router-to-router hops), one value per layer."""
    per_port = {}
    for line in path.read_text(errors="replace").splitlines():
        s = line.strip()
        if s.startswith("Layer Routed flits["):
            label, _, rest = s.partition(":")
            per_port[int(label[label.index("[") + 1:label.index("]")])] = \
                [float(v) for v in rest.split()]
    if any(p not in per_port for p in range(6)):
        return {}
    vertical = sum(per_port[4]) + sum(per_port[5])
    hops = sum(v for p in range(6) for v in per_port[p])
    out = {"TSV flits": vertical}
    if hops:
        out["TSV share"] = vertical / hops * 100
    if dims and makespan and len(per_port[4]) == dims[2] > 1:
        channels = 2 * dims[0] * dims[1] * (dims[2] - 1)   # up + down per vertical link
        out["TSV util"] = vertical / (channels * makespan) * 100
    return out


def table_from_logs(root: Path, dims=None) -> dict:
    """variant -> seed -> metric, from the raw logs and hotspot files only."""
    data = {}
    for vdir in sorted(p for p in root.iterdir() if p.is_dir()):
        for log in sorted(vdir.glob("seed_*.log")):
            seed = log.stem.split("_")[1]
            m = read_log(log)
            m.update(tsv_from_log(log, m.get("makespan"), dims))
            hj = vdir / f"seed_{seed}" / "hotspot.json"
            if hj.is_file():
                h = json.loads(hj.read_text())
                m["peak tile P"] = h.get("peak tile power")
                m["peak region P"] = h.get("peak region power")
            tc = vdir / f"seed_{seed}" / "temperature.csv"
            if tc.is_file():
                import csv
                with tc.open() as handle:
                    rows = list(csv.DictReader(handle))
                if rows:
                    peaks = [float(r["max_router_temperature"]) for r in rows]
                    m["peak temp"] = max(peaks)
                    m["avg temp"] = sum(float(r["average_router_temperature"])
                                        for r in rows) / len(rows)
                    m["hot reports"] = float(sum(t > 98.0 for t in peaks))
            rt = vdir / f"seed_{seed}" / "router_temp.txt"
            if rt.is_file():
                text = rt.read_text(errors="replace")
                at = text.rfind("#Steady State Temp")
                if at >= 0:
                    vals = []
                    for block in re.findall(r"XY\d+ = \[\n(.*?)\n\]", text[at:], re.S):
                        for row in block.split("\n")[:8]:     # 8 rows of 16, then pads
                            vals += [float(v) for v in row.split("\t")[:16]]
                    vals = [v for v in vals if v == v and abs(v) != float("inf")]
                    if vals:
                        m["steady peak"] = max(vals)
                        m["steady avg"] = sum(vals) / len(vals)
            data.setdefault(vdir.name, {})[seed] = m
    return data


def my_cell(a: dict, b: dict, key: str):
    seeds = sorted(s for s in set(a) & set(b)
                   if isinstance(a[s].get(key), float) and isinstance(b[s].get(key), float))
    if not seeds:
        return None
    diffs = [b[s][key] - a[s][key] for s in seeds]
    base = sum(a[s][key] for s in seeds) / len(seeds)
    if base == 0:
        return None
    m, sd, se = stats(diffs)
    n = len(diffs)
    if n == 1:
        mark = "1seed"
    elif m == 0:
        mark = "="
    elif se == 0 or abs(m) > T975.get(n - 1, 2.0) * se:
        mark = "*"
    else:
        mark = "ns"
    return m / base * 100, mark, seeds, diffs, base, sd, se


def check_v6(a: Audit, root: Path, example: tuple[str, str, str], dims=None) -> None:
    sys.path.insert(0, str(HERE))
    import compare_variants as cv          # the code that printed the table
    cv.TEST = "t"
    theirs = cv.load(root)
    mine = table_from_logs(root, dims)
    their_key = {"flits": "received flits", "avg delay": "avg delay (cyc)",
                 "max delay": "max delay (cyc)", "buffer wait": "avg buffer wait (cyc)",
                 "throughput": "avg throughput", "energy": "total energy (J)",
                 "dyn power": "avg dynamic power", "makespan": "makespan (cyc)",
                 "peak tile P": "peak tile power", "peak region P": "peak region power",
                 "peak temp": "peak temp (C)", "avg temp": "avg temp (C)",
                 "hot reports": "hot reports",
                 "steady peak": "steady peak (C)", "steady avg": "steady avg (C)",
                 "TSV flits": "TSV flits", "TSV share": "TSV share (%)",
                 "TSV util": "TSV util (%)"}
    static = mine.get("static", {})
    ref = mine.get("dynamic", {})
    bad, cells = [], 0
    for v in mine:
        if v == "static":
            continue
        for against, label in ((static, "static"), (ref, "dynamic")):
            if v == label or not against:
                continue
            for k, tk in their_key.items():
                mc = my_cell(against, mine[v], k)
                tc = cv.paired(theirs.get(label, {}), theirs.get(v, {}), tk)
                if mc is None and tc is None:
                    continue
                cells += 1
                if mc is None or tc is None or abs(mc[0] - tc[0]) > 1e-6 or mc[1] != tc[1]:
                    bad.append(f"{v} vs {label}, {k}: recomputed "
                               f"{'-' if mc is None else f'{mc[0]:+.3f}% {mc[1]}'}, table "
                               f"{'-' if tc is None else f'{tc[0]:+.3f}% {tc[1]}'}")
    a.result("V6", not bad and cells > 0,
             f"every table cell == recomputed from the raw logs with a separate parser "
             f"and separate statistics ({cells} cells)", "\n".join(bad))

    # one cell, step by step, for the report
    v, against, k = example
    base = mine.get(against, {})
    if v in mine and base:
        mc = my_cell(base, mine[v], k)
        if mc:
            pct, mark, seeds, diffs, mean_ref, sd, se = mc
            n = len(diffs)
            m = sum(diffs) / n
            a.say("")
            a.say(f"  Worked example: '{k}', {v} vs {against}")
            a.say(f"  {'seed':>6}{against:>16}{v:>16}{'difference':>16}")
            for s, dlt in zip(seeds, diffs):
                a.say(f"  {s:>6}{base[s][k]:>16.6g}{mine[v][s][k]:>16.6g}{dlt:>+16.6g}")
            crit = T975.get(n - 1, 2.0)
            a.say(f"  mean difference      = {m:+.6g}")
            a.say(f"  standard deviation   = {sd:.6g}")
            a.say(f"  standard error       = {sd:.6g} / sqrt({n}) = {se:.6g}")
            a.say(f"  t critical (df={n - 1})   = {crit}  ->  threshold {crit * se:.6g}")
            a.say(f"  percentage           = {m:+.6g} / {mean_ref:.6g} = {pct:+.2f} %")
            a.say(f"  |mean| {'>' if mark == '*' else '<='} threshold  ->  {pct:+.1f} % {mark}")


def check_v7(a: Audit, runs) -> None:
    suites = [("stage 2", "tests/test_stage2_measurement.py"),
              ("stage 2b", "tests/test_stage2b_groundtruth.py"),
              ("stage 5", "tests/test_stage5_endtoend.py")]
    bad, n = [], 0
    for name, seed, d in runs:
        for label, script in suites:
            if name.startswith("static") and label == "stage 5":
                continue          # no generated tables in a static run
            r = subprocess.run([sys.executable, str(HERE / script), "--bin-dir", str(d)],
                               capture_output=True, text=True)
            n += 1
            # a crash prints nothing to stdout: show the error instead
            tail = (r.stdout.strip().splitlines() or r.stderr.strip().splitlines() or [""])[-1]
            if r.returncode != 0:
                bad.append(f"{name}/{seed} {label}: {tail}")
    a.result("V7", not bad and n > 0,
             f"existing measurement and whole-run test suites pass on every kept run "
             f"({n} suite runs)", "\n".join(bad))


def check_v9(a: Audit, root: Path, runs) -> None:
    path = root / "arrivals.txt"
    if not path.is_file():
        a.result("V9", None, "no arrival times (every application queued at cycle 0)")
        return
    arrivals = {}
    for line in path.read_text().splitlines():
        f = line.split()
        if len(f) >= 2 and not line.startswith("#"):
            arrivals[int(f[0])] = int(f[1])
    bad, n_runs, n_edges, no_ids = [], 0, 0, set()
    # 1. every run (all versions, all seeds): starts as the metrics saw them
    for pj in sorted(root.glob("*/seed_*/paper.json")):
        m = json.loads(pj.read_text())
        where = f"{pj.parent.parent.name}/{pj.parent.name}"
        if m.get("early_starts") is None:
            no_ids.add(pj.parent.parent.name)
            continue
        n_runs += 1
        if m["early_starts"]:
            bad.append(f"{where}: {m['early_starts']} applications started before arriving")
    # 2. kept runs: every edge of every table the run used, straight from the
    # ledgers (not through paper_metrics)
    for name, seed, d in runs:
        leds = sorted((d / "epoch_traffic").glob("ledger_epoch_*.json"))
        leds += [p for p in (d / "task_ledger.json",) if p.is_file()]
        for led in leds:
            for app in json.loads(led.read_text()).get("apps", []):
                due = arrivals.get(int(app["id"]), 0)
                for e in app.get("edges", []):
                    n_edges += 1
                    if int(e["window_on"]) < due:
                        bad.append(f"{name}/{seed} {led.name}: app {app['id']} opens at "
                                   f"{e['window_on']}, arrives at {due}")
                        break
    a.result("V9", not bad and n_runs > 0,
             f"no application starts before it arrives ({len(arrivals)} arrivals; "
             f"{n_runs} runs' start times, {n_edges} ledger edges of the kept runs)",
             "\n".join(bad))
    if no_ids:
        a.result("V9i", None, f"start times not recorded, not checked: {', '.join(sorted(no_ids))}")


def check_v8(a: Audit, path: Path | None) -> None:
    if not path:
        a.result("V8", None, "static thermal threshold not checked (no --temp-log)")
        return
    rows = [l.split() for l in path.read_text().splitlines() if l.strip() and not l.startswith("#")]
    if not rows:
        a.result("V8", False, f"{path} is empty: the static mapper ran no thermal rounds")
        return
    hi = max(float(r[1]) for r in rows)
    lo = min(float(r[2]) for r in rows)
    blocked = [int(r[3]) for r in rows]
    thr = float(rows[0][5])
    rounds_blocking = sum(1 for b in blocked if b > 0)
    a.result("V8", None,
             f"static mapper, {len(rows)} thermal rounds: temperatures {lo:g} .. {hi:g}, "
             f"threshold {thr:g}; tiles blocked in {rounds_blocking} rounds "
             f"(at most {max(blocked)} tiles at once)"
             + ("" if rounds_blocking else
                " -> the static thermal block NEVER activates on this workload"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--temp-log", type=Path)
    ap.add_argument("--report", type=Path)
    ap.add_argument("--smoothing", type=float, default=0.5)
    ap.add_argument("--dims", default="16,8,4")
    ap.add_argument("--example", default="congest,dynamic,peak region P",
                    help="variant,against,metric for the worked example")
    args = ap.parse_args()
    dims = tuple(int(v) for v in args.dims.split(","))

    a = Audit()
    a.say(f"PHASE 1 AUDIT: {args.root}")
    runs = kept_runs(args.root)
    a.say(f"kept runs (all files): {', '.join(f'{n}/{s}' for n, s, _ in runs) or 'NONE'}")
    if not runs:
        a.say("re-run compare_variants.sh with KEEP_FULL=1")
        return 1
    a.say("")
    check_v0(a, args.root)
    check_v1(a, args.root)
    check_v2(a, runs, args.smoothing)
    check_v3(a, runs)
    check_v4(a, runs)
    check_v5(a, runs, dims)
    check_v6(a, args.root, tuple(args.example.split(",")), dims)
    a.say("")
    check_v7(a, runs)
    check_v8(a, args.temp_log)
    check_v9(a, args.root, runs)

    fails = [r for r in a.rows if r[1] == "FAIL"]
    passes = [r for r in a.rows if r[1] == "PASS"]
    a.say("")
    a.say(f"SUMMARY: {len(passes)} passed, {len(fails)} failed, "
          f"{len(a.rows) - len(passes) - len(fails)} informational")
    if args.report:
        args.report.write_text("\n".join(a.lines) + "\n")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
