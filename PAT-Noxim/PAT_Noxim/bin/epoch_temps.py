#!/usr/bin/env python3
"""Per-epoch temperatures of the kept runs of one comparison (Noxim -epoch_temp).

    python3 epoch_temps.py results_thermal_cal/graph3_e100

For each version, on the first kept seed: the epoch with the hottest tile, the
layer that tile is on, the mean of each layer at that epoch, and every epoch's
peak/mean. Shows whether a placement could have changed the peak at all (an
epoch whose applications were all placed before any temperature was measured
is the same for every version) and how much of the chip differs (peak - mean).
"""
import argparse
import json
import re
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--dims", default="16,8,4")
    args = ap.parse_args()
    gw, gl, gh = (int(v) for v in args.dims.split(","))
    per_layer = gw * gl

    for row in sorted(p for p in args.root.iterdir() if p.is_dir()):
        seeds = sorted(s for s in row.glob("seed_*") if s.is_dir()
                       and any(s.rglob("runtime_state_epoch_*.json")))
        if not seeds:
            continue
        files = sorted(seeds[0].rglob("runtime_state_epoch_*.json"),
                       key=lambda p: int(re.search(r"(\d+)\.json$", p.name).group(1)))
        ep = []
        for p in files:
            d = json.loads(p.read_text())
            r = d.get("routers") or []
            if r and "temp_c" in r[0]:
                t = [float(x["temp_c"]) for x in r]
                hot = max(range(len(t)), key=t.__getitem__)
                lay = [sum(t[z * per_layer:(z + 1) * per_layer]) / per_layer for z in range(gh)]
                ep.append((d["cycle"], max(t), sum(t) / len(t), hot // per_layer, lay))
        if not ep:
            print(f"{row.name:14s} no temperatures (run Noxim with -epoch_temp)")
            continue
        i = max(range(len(ep)), key=lambda k: ep[k][1])
        print(f"{row.name:14s} {seeds[0].name}: {len(ep)} epochs; peak {ep[i][1]:.2f} C at epoch {i + 1}"
              f" (cycle {ep[i][0]}, hottest tile on z={ep[i][3]}); layer means then "
              + " ".join(f"{v:.1f}" for v in ep[i][4]))
        print("   peak/mean per epoch: " + "  ".join(f"{a:.1f}/{b:.1f}" for _, a, b, _, _ in ep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
