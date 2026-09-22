#!/usr/bin/env python3
"""STAGE 2 - Noxim's measurements.

Validates every runtime_state_epoch_NNN.json. These files are the *only*
evidence the system has about what actually happened in the network, so if a
measurement is impossible (delivery before a window opens, packets exceeding
flits, a count going backwards) every downstream decision is built on sand.

    python3 test_stage2_measurement.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (Checker, STATE_RE, TRAFFIC_RE, default_bin_dir,  # noqa: E402
                    load_json, numbered, read_traffic)

MIN_FLITS_PER_PACKET = 1  # a packet is at least one flit


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    ap.add_argument("--initial", type=Path, default=None,
                    help="initial traffic table (default: <bin-dir>/traffic_pair.txt)")
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    epoch_dir = bd / "epoch_traffic"
    initial = args.initial or (bd / "traffic_pair.txt")

    c = Checker("STAGE 2", "Noxim measurements: are the observations physically possible?")
    states = numbered(str(epoch_dir / "runtime_state_epoch_*.json"), STATE_RE)
    if not states:
        c.skip(f"no runtime_state files in {epoch_dir} - run noxim in epoch mode first")
        return c.report()
    if not initial.is_file():
        c.skip(f"{initial} not found")
        return c.report()

    tables = dict(numbered(str(epoch_dir / "traffic_epoch_*.txt"), TRAFFIC_RE))

    def active_table(n: int) -> Path:
        prior = [k for k in tables if k < n]
        return tables[max(prior)] if prior else initial

    # --- file-level structure --------------------------------------------
    bad_struct = []
    docs = []
    for n, p in states:
        d = load_json(p)
        if "flows" not in d or "cycle" not in d or "epoch" not in d:
            bad_struct.append(f"{p.name}: keys={list(d)}")
        docs.append((n, p, d))
    c.check("S2.1", "every state file has epoch, cycle and flows",
            not bad_struct, "\n".join(bad_struct[:5]))
    if bad_struct:
        return c.report()

    nums = [n for n, _, _ in docs]
    c.check("S2.2", f"epoch numbers are contiguous from 1 to {len(nums)}",
            nums == list(range(1, len(nums) + 1)),
            f"got {nums[:5]}...{nums[-3:]}" if nums else "")

    labels = [d["epoch"] for _, _, d in docs]
    c.check("S2.3", "the epoch recorded inside each file matches its filename",
            labels == nums, f"filenames {nums[:5]} vs contents {labels[:5]}")

    cycles = [d["cycle"] for _, _, d in docs]
    c.check("S2.4", "simulated cycle strictly increases across epochs",
            all(b > a for a, b in zip(cycles, cycles[1:])),
            f"cycles: {cycles[:6]}...")

    # --- flow set matches the table that was actually loaded -------------
    set_errs = []
    for n, p, d in docs:
        table = active_table(n)
        expected = {(r["src"], r["dst"]) for r in read_traffic(table)}
        got = {(f["src"], f["dst"]) for f in d["flows"]}
        if got != expected:
            set_errs.append(f"{p.name} vs {table.name}: "
                            f"{len(expected - got)} missing, {len(got - expected)} extra")
    c.check("S2.5", "each state reports exactly the flows of the table loaded then",
            not set_errs, "\n".join(set_errs[:5]))

    # --- per-flow physical sanity ----------------------------------------
    neg, pkt_gt_flit, future, ghost, silent = [], [], [], [], []
    for n, p, d in docs:
        cyc = d["cycle"]
        for f in d["flows"]:
            k = (f["src"], f["dst"])
            rf, rp, lfc = f["received_flits"], f["received_packets"], f["last_flit_cycle"]
            if rf < 0 or rp < 0:
                neg.append(f"{p.name} {k}: flits={rf} packets={rp}")
            if rp * MIN_FLITS_PER_PACKET > rf:
                pkt_gt_flit.append(f"{p.name} {k}: {rp} packets but only {rf} flits")
            if lfc > cyc:
                future.append(f"{p.name} {k}: last_flit_cycle={lfc} > cycle={cyc}")
            if rf > 0 and lfc < 0:
                ghost.append(f"{p.name} {k}: {rf} flits but last_flit_cycle={lfc}")
            if rf == 0 and lfc >= 0:
                silent.append(f"{p.name} {k}: 0 flits but last_flit_cycle={lfc}")

    c.check("S2.6", "no negative flit/packet counts", not neg, "\n".join(neg[:5]))
    c.check("S2.7", "packets never exceed flits (a packet is >= 1 flit)",
            not pkt_gt_flit, "\n".join(pkt_gt_flit[:5]))
    c.check("S2.8", "no flit is reported as arriving after the current cycle",
            not future, "\n".join(future[:5]))
    c.check("S2.9", "a flow with delivery has a real last_flit_cycle",
            not ghost, "\n".join(ghost[:5]))
    c.check("S2.10", "a flow with zero delivery reports last_flit_cycle = -1",
            not silent, "\n".join(silent[:5]))

    # --- monotonicity: the core measurement invariant ---------------------
    prev_f: dict[tuple[int, int], int] = {}
    prev_p: dict[tuple[int, int], int] = {}
    reg_f, reg_p = [], []
    for n, p, d in docs:
        for f in d["flows"]:
            k = (f["src"], f["dst"])
            if k in prev_f and f["received_flits"] < prev_f[k]:
                reg_f.append(f"{p.name} {k}: flits {prev_f[k]} -> {f['received_flits']}")
            if k in prev_p and f["received_packets"] < prev_p[k]:
                reg_p.append(f"{p.name} {k}: packets {prev_p[k]} -> {f['received_packets']}")
            prev_f[k] = max(prev_f.get(k, 0), f["received_flits"])
            prev_p[k] = max(prev_p.get(k, 0), f["received_packets"])
    c.check("S2.11", "received_flits never decreases for any flow",
            not reg_f, "\n".join(reg_f[:5]))
    c.check("S2.12", "received_packets never decreases for any flow",
            not reg_p, "\n".join(reg_p[:5]))

    # --- the network did something ---------------------------------------
    final_total = sum(f["received_flits"] for f in docs[-1][2]["flows"])
    overall = sum(prev_f.values())
    c.check("S2.13", "traffic actually flowed (non-zero delivery observed)",
            overall > 0, f"total delivered across all flows = {overall}")

    print(f"\n  summary: {len(docs)} epochs, "
          f"{len(prev_f)} distinct flows observed, "
          f"{overall} flits delivered cumulatively, "
          f"final-epoch table total = {final_total}")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
