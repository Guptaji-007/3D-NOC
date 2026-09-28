#!/usr/bin/env python3
"""Measure how concentrated each run's injection is over time.

    python3 check_concurrency.py traffic_baseline.txt epoch_traffic <epoch_cycles> <sim>

Offered injection per cycle is the sum of pir over every row whose window
covers that cycle. Static uses one table for the whole run. The dynamic run
loads traffic_epoch_NNN.txt at each boundary, so table k is live during
[k*epoch, (k+1)*epoch).

If both runs deliver the same volume but the dynamic run's offered load is
peakier, the extra delay is congestion from concentrating the same traffic
into fewer cycles - not from doing more work.
"""
import re
import sys
from pathlib import Path


def rows(path):
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("%"):
            f = line.split()
            out.append((float(f[2]), int(f[4]), int(f[5])))
    return out


def profile(series, sim):
    """series: list of (table_rows, live_from, live_to)"""
    load = [0.0] * (sim + 1)
    for table, lo, hi in series:
        for c in range(max(0, lo), min(sim, hi)):
            for pir, on, off in table:
                if on <= c < off:
                    load[c] += pir
    return load


def report(name, load):
    active = [x for x in load if x > 0]
    peak = max(load) if load else 0
    total = sum(load)
    print(f"{name:<10} peak {peak:8.2f}   mean-while-active {(total/len(active) if active else 0):8.2f}"
          f"   active cycles {len(active):6d}   total offered {total:10.1f}")
    return peak, len(active)


def main() -> int:
    base, epoch_dir, epoch, sim = (sys.argv[1], Path(sys.argv[2]),
                                   int(sys.argv[3]), int(sys.argv[4]))

    static = profile([(rows(base), 0, sim)], sim)

    # dynamic: baseline table until the first boundary, then each epoch table
    series = [(rows(base), 0, epoch)]
    tables = sorted(epoch_dir.glob("traffic_epoch_*.txt"),
                    key=lambda p: int(re.search(r"(\d+)", p.name).group(1)))
    for path in tables:
        k = int(re.search(r"(\d+)", path.name).group(1))
        series.append((rows(path), k * epoch, (k + 1) * epoch))
    # the last table stays loaded until the end of the run
    if tables:
        last_k = int(re.search(r"(\d+)", tables[-1].name).group(1))
        series.append((rows(tables[-1]), (last_k + 1) * epoch, sim))
    dynamic = profile(series, sim)

    print()
    sp, sa = report("STATIC", static)
    dp, da = report("DYNAMIC", dynamic)

    print()
    if sp:
        print(f"peak offered load   : {(dp - sp) / sp * 100:+.1f}%")
    if sa:
        print(f"active cycles       : {(da - sa) / sa * 100:+.1f}%")
    print()
    print("A higher peak with fewer active cycles at matched volume means the")
    print("dynamic run concentrates the same traffic into a shorter burst,")
    print("which is what raises queueing delay and buffer wait.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
