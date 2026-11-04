#!/usr/bin/env python3
"""Lifetime reliability (MTTF) from per-tile, per-epoch temperatures.

    from reliability import system_mttf
    system_mttf([(temps_c_of_every_tile, epoch_cycles), ...])

The RAMP model (Srinivasan et al., "The Case for Lifetime Reliability-Aware
Microprocessors", ISCA 2004), driven by temperature only: current density and
supply voltage are the same on every tile and in every version, so only the
temperature a placement causes can change a failure rate.

  EM    electromigration         rate ~ exp(-Ea/kT),               Ea = 0.9 eV
  SM    stress migration         rate ~ |T0 - T|^2.5 exp(-Ea/kT),  T0 = 500 K, Ea = 0.9 eV
  TDDB  gate-oxide breakdown     rate ~ exp(-(X + Y/T + Z T)/kT),
                                 X = 0.759 eV, Y = -66.8 eV K, Z = -8.37e-4 eV/K (V = 1 V)
  TC    thermal cycling          rate ~ (T_avg - T_ambient)^2.35   (Coffin-Manson,
                                 on the tile's time-averaged temperature, as RAMP
                                 does: epoch-to-epoch swings of ~100 ns are not
                                 physical thermal cycles)

The run's temperature trace is taken to repeat (the workload runs
continuously). Each tile's failure rate per mechanism is its time average
over the epochs (weighted by epoch length); the chip fails when any tile
fails, so rates add (sum-of-failure-rates): MTTF = 1 / sum over tiles and
mechanisms. Constants as in RAMP: every mechanism contributes equally at the
qualification point, here every tile at 85 C for a 30-year chip, so the
years are relative to that assumption. Compare versions by the ratio (the
tables show % vs static).
"""
from __future__ import annotations

import math

K_B = 8.617333e-5             # eV/K
T_QUAL = 85.0 + 273.15        # qualification temperature (K)
MTTF_QUAL = 30.0              # years, whole chip, every tile at T_QUAL
T_AMBIENT = 45.0 + 273.15     # HotSpot ambient in Noxim (K)

EA_EM = 0.9
EA_SM, T0_SM, N_SM = 0.9, 500.0, 2.5
X_TDDB, Y_TDDB, Z_TDDB = 0.759, -66.8, -8.37e-4
Q_TC = 2.35

MECHANISMS = ("EM", "SM", "TDDB", "TC")


def _rate(mech: str, t: float) -> float:
    """Failure rate up to a constant; t in kelvin."""
    if mech == "EM":
        return math.exp(-EA_EM / (K_B * t))
    if mech == "SM":
        return abs(T0_SM - t) ** N_SM * math.exp(-EA_SM / (K_B * t))
    if mech == "TDDB":
        return math.exp(-(X_TDDB + Y_TDDB / t + Z_TDDB * t) / (K_B * t))
    if mech == "TC":
        return max(t - T_AMBIENT, 0.0) ** Q_TC
    raise ValueError(mech)


_RATE_QUAL = {m: _rate(m, T_QUAL) for m in MECHANISMS}


def system_mttf(epochs: list[tuple[list[float], float]]) -> dict:
    """epochs: (temperature in C of every tile, epoch length in cycles).
    -> {"mttf (years)": chip, "mttf EM (years)": ..., ...}; {} without data."""
    epochs = [(t, c) for t, c in epochs if t and c > 0]
    if not epochs:
        return {}
    n = len(epochs[0][0])
    total = sum(c for _, c in epochs)
    # one tile at T_QUAL: each mechanism 1/4 of the tile's rate, and n tiles
    # at T_QUAL give the chip MTTF_QUAL years
    per_mech_qual = 1.0 / (len(MECHANISMS) * n * MTTF_QUAL)
    lam = {m: 0.0 for m in MECHANISMS}
    for i in range(n):
        avg_k = sum(t[i] * c for t, c in epochs) / total + 273.15
        for m in MECHANISMS:
            if m == "TC":
                r = _rate(m, avg_k)
            else:
                r = sum(_rate(m, t[i] + 273.15) * c for t, c in epochs) / total
            lam[m] += per_mech_qual * r / _RATE_QUAL[m]
    out = {"mttf (years)": 1.0 / sum(lam.values())}
    for m in MECHANISMS:
        out[f"mttf {m} (years)"] = 1.0 / lam[m]
    return out


if __name__ == "__main__":
    # self-check: a chip at the qualification temperature lives MTTF_QUAL
    for c, label in ((85.0, "all tiles 85 C"), (80.0, "all tiles 80 C"), (90.0, "all tiles 90 C")):
        r = system_mttf([([c] * 512, 100)])
        print(f"{label}: " + "  ".join(f"{k.split(' (')[0]} {v:.2f}" for k, v in r.items()))
