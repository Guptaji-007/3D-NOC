#!/usr/bin/env python3
"""Where does each version put its energy, layer by layer, and what steady
temperature does each layer get?

    python3 layer_breakdown.py results_scaled/graph3_x100_e10000

All versions use the same total energy, so a version that comes out cooler in
the thermal model must have moved energy somewhere that heats the chip less,
for example to the layers nearer the heat sink. This prints, per version:

  energy share   % of the run's dynamic energy (router + core) on each layer,
                 from the end-of-run state of every kept run (seed 1)
  steady temp    mean steady-state router temperature per layer (C), averaged
                 over all seeds (router_temp.txt)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_variants import steady_temps  # noqa: E402

GW, GL, GH = 16, 8, 4


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    root = Path(sys.argv[1])
    order = [l.split()[0] for l in (root / "variants.txt").read_text().splitlines()
             if l.split()] if (root / "variants.txt").is_file() else []
    names = ["static"] + [n for n in order if (root / n).is_dir()] or \
        sorted(p.name for p in root.iterdir() if p.is_dir())

    print(f"{'':<10}" + "".join(f"{'layer ' + str(z):>12}" for z in range(GH)))
    for name in names:
        vdir = root / name
        # energy per layer, from every kept end-of-run state
        energy = [0.0] * GH
        for final in vdir.glob("seed_*/full/epoch_traffic/runtime_state_final.json"):
            for r in json.loads(final.read_text()).get("routers", []):
                energy[int(r["node"]) // (GW * GL)] += float(r["router_dyn"]) + float(r["core_dyn"])
        total = sum(energy)
        # steady temperature per layer, averaged over seeds
        temps, runs = [0.0] * GH, 0
        for rt in vdir.glob("seed_*/router_temp.txt"):
            t = steady_temps(rt, GW, GL)
            if len(t) == GW * GL * GH:
                runs += 1
                for z in range(GH):
                    layer = t[z * GW * GL:(z + 1) * GW * GL]
                    temps[z] += sum(layer) / len(layer)
        if total:
            print(f"{name:<10}" + "".join(f"{100 * e / total:>11.1f}%" for e in energy)
                  + "   energy share")
        if runs:
            print(f"{'':<10}" + "".join(f"{t / runs:>11.1f}C" for t in temps)
                  + f"   steady temp ({runs} seeds)")
    print("\nlayer 0 is the first layer in Noxim's numbering (z = 0); which end of "
          "the stack the heat sink is on is set by the HotSpot layer file")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
