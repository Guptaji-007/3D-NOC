#!/usr/bin/env python3
"""Absolute values of every algorithm in comparison folders, for charts.

    python3 export_values.py results_std/graph3_e100 results_std/graph3_e50 ...

Prints one CSV line per folder and algorithm: the mean and the standard
deviation over seeds of running time, delay, energy, peak and mean epoch
temperature, MTTF and waiting time, read exactly as compare_variants.py reads
them. Paste the output, or save it with `> values.csv`.
"""
import sys
from math import sqrt
from pathlib import Path

from compare_variants import load

METRICS = [("time_cyc", "makespan (cyc)"), ("delay_cyc", "avg delay (cyc)"),
           ("maxdelay_cyc", "max delay (cyc)"), ("energy_J", "total energy (J)"),
           ("peak_C", "epoch peak (C)"), ("mean_C", "epoch mean (C)"),
           ("mttf_y", "MTTF (years)"), ("wait_cyc", "wait mean (cyc)"),
           ("flits", "received flits"), ("tsv_edges", "TSV edges"),
           ("node_layer", "node layer"), ("tsv_flits", "TSV flits"),
           ("tsv_share_pct", "TSV share (%)"), ("tsv_util_pct", "TSV util (%)")]


def stats(vals):
    vals = [v for v in vals if isinstance(v, (int, float)) and v == v]
    if not vals:
        return "", "", 0
    m = sum(vals) / len(vals)
    sd = sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0
    return f"{m:.6g}", f"{sd:.4g}", len(vals)


def main() -> int:
    print("folder,algorithm,seeds," + ",".join(f"{k},{k}_sd" for k, _ in METRICS))
    for arg in sys.argv[1:]:
        root = Path(arg)
        if not root.is_dir():
            print(f"# missing {arg}")
            continue
        for name, seeds in load(root).items():
            cells, n = [], 0
            for _, label in METRICS:
                m, sd, k = stats([s.get(label) for s in seeds.values()])
                cells += [m, sd]
                n = max(n, k)
            copy = next((p for p in root.resolve().parts if p.startswith("3D-NOC") or p == "3D_NoC"), "")
            print(f"{copy}/{root.parent.name}/{root.name},{name},{n}," + ",".join(cells))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
