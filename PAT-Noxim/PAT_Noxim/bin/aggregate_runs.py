#!/usr/bin/env python3
"""Aggregate several seeded static-vs-dynamic repetitions.

    python3 aggregate_runs.py sweep/rep_*.json

Injection is probabilistic, so a single run pair cannot separate a real effect
from sampling noise. This reports each metric's mean across repetitions and
the mean PAIRED difference (dynamic - static within the same seed), with a
standard error. A difference is only called significant when it exceeds twice
its standard error.
"""
import json
import sys
from math import sqrt

ORDER = [
    ("VALIDITY GATE", ["received packets", "received flits"]),
    ("LATENCY", ["avg delay (cyc)", "max delay (cyc)", "avg buffer wait (cyc)"]),
    ("THROUGHPUT", ["avg throughput", "throughput / IP"]),
    ("ENERGY", ["total energy (J)", "cores energy (J)", "routers energy (J)"]),
    ("POWER", ["avg power (J/cyc)", "avg dynamic power"]),
]


def mean(xs):
    return sum(xs) / len(xs)


def stdev(xs):
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def main() -> int:
    paths = sys.argv[1:]
    if not paths:
        print("usage: aggregate_runs.py rep_*.json")
        return 2
    reps = [json.loads(open(p).read()) for p in paths]
    n = len(reps)

    print(f"\n{n} seeded repetitions, paired within each seed\n")
    print(f"{'':<26}{'STATIC':>14}{'DYNAMIC':>14}"
          f"{'PAIRED DIFF':>16}{'':>6}")

    for title, labels in ORDER:
        print(f"\n-- {title} " + "-" * max(0, 60 - len(title)))
        for label in labels:
            s = [r["static"].get(label) for r in reps]
            d = [r["dynamic"].get(label) for r in reps]
            if any(v is None for v in s + d):
                print(f"{label:<26}{'-':>14}{'-':>14}{'-':>16}")
                continue
            diffs = [b - a for a, b in zip(s, d)]
            md, sd = mean(diffs), stdev(diffs)
            se = sd / sqrt(n) if n > 1 else 0.0
            pct = md / mean(s) * 100 if mean(s) else 0.0
            # two standard errors is the usual bar for calling an effect real
            verdict = "*" if n > 1 and abs(md) > 2 * se and se > 0 else "ns"
            print(f"{label:<26}{mean(s):>14,.4g}{mean(d):>14,.4g}"
                  f"{pct:>+15.1f}%{verdict:>6}")

    print("\n  *  = |mean paired difference| > 2 standard errors (real effect)")
    print("  ns = not separable from run-to-run noise at this sample size")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
