#!/usr/bin/env python3
"""Per-epoch hot-spot metrics from Noxim's runtime state files.

    python3 epoch_hotspot.py <epoch_dir> [--dims 16,8,4] [--json out.json]

Temperature follows RECENT power, not the total since cycle 0, so each epoch
is measured on its own: a tile's dynamic energy in that epoch (router + core,
the difference between consecutive cumulative snapshots), divided by the
epoch's length. The worst epoch is reported.

  peak tile power     hottest single tile, worst epoch          (J/cycle)
  peak region power   hottest tile plus its 4 lateral and 2 vertical
                      neighbours - heat spreads, so a cluster of warm tiles
                      can run hotter than one very hot tile    (J/cycle)
  peak hotspot ratio  hottest tile / average tile, over BUSY epochs only
                      (total activity >= 25 % of the busiest epoch); in a
                      near-idle drain epoch one active tile would give a
                      huge, meaningless ratio
  mean hotspot ratio  the same ratio averaged over busy epochs

With Noxim's -epoch_temp each tile also carries the steady-state temperature
of its epoch's power ("temp_c"):
  epoch peak temp     hottest tile, worst epoch                     (C)
  epoch mean temp     average tile temperature, averaged over epochs
                      weighted by epoch length                      (C)
  mttf (years)        chip lifetime from those temperatures (reliability.py:
                      RAMP EM, SM, TDDB, TC; sum of failure rates), and
                      each mechanism's own (mttf EM (years), ...)
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from reliability import system_mttf


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("epoch_dir", type=Path)
    ap.add_argument("--dims", default="16,8,4")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    gw, gl, gh = (int(v) for v in args.dims.split(","))

    found = []
    for p in args.epoch_dir.glob("runtime_state_epoch_*.json"):
        m = re.search(r"(\d+)\.json$", p.name)
        found.append((int(m.group(1)), p))
    found.sort()

    prev, prev_cycle, epochs, temps, tile_temps = {}, 0, [], [], []
    for _, p in found:
        d = json.loads(p.read_text())
        routers = d.get("routers")
        if not routers:
            continue
        cum = {int(r["node"]): float(r["router_dyn"]) + float(r["core_dyn"])
               for r in routers}
        cycles = d["cycle"] - prev_cycle
        if cycles > 0 and "temp_c" in routers[0]:
            t = [float(r["temp_c"]) for r in routers]
            temps.append((max(t), sum(t) / len(t), cycles))
            tile_temps.append((t, cycles))
        if cycles > 0:
            epochs.append(({n: max(0.0, v - prev.get(n, 0.0)) / cycles
                            for n, v in cum.items()}, d["cycle"]))
        prev, prev_cycle = cum, d["cycle"]

    out = {"epochs": len(epochs)}
    if not epochs:
        out["error"] = "no runtime states with a per-router section"
    else:
        def neighbours(n):
            x, y, z = n % gw, (n // gw) % gl, n // (gw * gl)
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
                               (0, 0, 1), (0, 0, -1)):
                a, b, c = x + dx, y + dy, z + dz
                if 0 <= a < gw and 0 <= b < gl and 0 <= c < gh:
                    yield a + b * gw + c * gw * gl

        totals = [sum(e.values()) for e, _ in epochs]
        busiest = max(totals)
        ratios, peak_tile, peak_region, worst_cycle = [], 0.0, 0.0, None
        for (power, cycle), total in zip(epochs, totals):
            top = max(power.values())
            if top > peak_tile:
                peak_tile, worst_cycle = top, cycle
            peak_region = max(peak_region, max(
                v + sum(power.get(m, 0.0) for m in neighbours(n))
                for n, v in power.items()))
            if busiest > 0 and total >= 0.25 * busiest:
                mean = total / len(power)
                if mean > 0:
                    ratios.append(top / mean)
        out.update({
            "peak tile power": peak_tile,
            "peak region power": peak_region,
            "peak hotspot ratio": max(ratios) if ratios else None,
            "mean hotspot ratio": sum(ratios) / len(ratios) if ratios else None,
            "busy epochs": len(ratios),
            "worst epoch ends at cycle": worst_cycle,
        })
    if temps:
        out["epoch peak temp"] = max(t for t, _, _ in temps)
        out["epoch mean temp"] = (sum(m * c for _, m, c in temps)
                                  / sum(c for _, _, c in temps))
        out.update(system_mttf(tile_temps))

    if args.json:
        args.json.write_text(json.dumps(out, indent=2))
    for k, v in out.items():
        print(f"{k:28}{v:.4g}" if isinstance(v, float) else f"{k:28}{v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
