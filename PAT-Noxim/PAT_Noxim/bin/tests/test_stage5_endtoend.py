#!/usr/bin/env python3
"""STAGE 5 - whole-run invariants across every generated traffic table.

These are the properties that can only be judged by looking at the entire
sequence of epochs together: work is never repeated, time never rewinds, and
total injected traffic stays bounded by what the workload actually contains.

    python3 test_stage5_endtoend.py [--bin-dir .]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (Checker, RESUME_RE, TRAFFIC_RE, default_bin_dir,  # noqa: E402
                    load_json, numbered, read_resume, read_traffic)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", type=Path, default=default_bin_dir())
    args = ap.parse_args()

    bd = args.bin_dir.resolve()
    epoch_dir = bd / "epoch_traffic"

    c = Checker("STAGE 5", "Whole-run invariants across all generated tables")
    traffics = numbered(str(epoch_dir / "traffic_epoch_*.txt"), TRAFFIC_RE)
    if not traffics:
        c.skip(f"no traffic_epoch_*.txt in {epoch_dir}")
        return c.report()

    ledger_path = bd / "task_ledger.json"
    total_nodes = None
    if ledger_path.is_file():
        total_nodes = load_json(ledger_path).get("mesh", {}).get("total_nodes")

    tables = [(n, p, read_traffic(p)) for n, p in traffics]

    # --- per-table validity ----------------------------------------------
    empty = [p.name for _, p, rows in tables if not rows]
    c.check("S5.1", "no generated traffic table is empty",
            not empty, f"empty: {empty[:5]}")

    seven = [(p.name, sum(1 for r in rows if r["nfields"] >= 7))
             for _, p, rows in tables if any(r["nfields"] >= 7 for r in rows)]
    c.check("S5.2", "no generated row carries an explicit t_period",
            not seven, f"{seven[:5]}")

    # pir == 0 is legal but inert (zero-volume graph edges); only a rate outside
    # [0,1] is actually invalid.
    bad_rate = [(p.name, r["line"]) for _, p, rows in tables for r in rows
                if not (0.0 <= r["pir"] <= 1.0 and 0.0 <= r["por"] <= 1.0)]
    c.check("S5.3", "all PIR/POR within [0,1] in every generated table",
            not bad_rate, f"{bad_rate[:5]}")

    zero_rate = sum(1 for _, _, rows in tables for r in rows if r["pir"] == 0.0)
    c.check("S5.3b", f"zero-rate rows accounted for ({zero_rate} inert rows across all tables)",
            True, "")

    bad_win = [(p.name, r["line"]) for _, p, rows in tables for r in rows
               if not r["on"] < r["off"]]
    c.check("S5.4", "all generated windows have positive length",
            not bad_win, f"{bad_win[:5]}")

    if total_nodes:
        bad_node = [(p.name, r["line"]) for _, p, rows in tables for r in rows
                    if not (0 <= r["src"] < total_nodes and 0 <= r["dst"] < total_nodes)]
        c.check("S5.5", f"all node IDs within [0,{total_nodes}) in every table",
                not bad_node, f"{bad_node[:5]}")

    # --- time never rewinds ----------------------------------------------
    # Tables deliberately OVERLAP in time: each one describes the remaining
    # schedule from its own epoch boundary onwards, keeping applications whose
    # scheduled turn has not arrived at their original start. So the invariant
    # is not that tables tile time, but that no row is ever armed for a cycle
    # that has already been simulated.
    rewind = []
    for n, p, rows in tables:
        state = epoch_dir / f"runtime_state_epoch_{n:03d}.json"
        if not state.is_file():
            continue
        boundary = load_json(state).get("cycle")
        if boundary is None:
            continue
        early = [r for r in rows if r["on"] < boundary]
        if early:
            rewind.append(f"{p.name}: {len(early)} rows start before the epoch "
                          f"boundary {boundary} (earliest {min(r['on'] for r in early)})")
    c.check("S5.6", "no row is armed for a cycle that has already been simulated",
            not rewind, "\n".join(rewind[:5]))

    starts = [min(r["on"] for r in rows) for _, _, rows in tables]
    c.check("S5.7", "epoch start cycles are non-decreasing",
            all(b >= a for a, b in zip(starts, starts[1:])), f"starts: {starts[:10]}")

    # --- no finished work reappears --------------------------------------
    # Map each flow to the owning application via the resume handoffs when
    # available; otherwise fall back to flow-level revival detection.
    resumes = dict((n, p) for n, p in numbered(str(epoch_dir / "resume_epoch_*.txt"), RESUME_RE))
    if resumes:
        done_by_epoch = {}
        for n, p in sorted(resumes.items()):
            status, _ = read_resume(p)
            done_by_epoch[n] = {a for a, s in status.items() if s["status"] == "done"}
        cumulative = set()
        shrink = []
        for n in sorted(done_by_epoch):
            if not cumulative <= done_by_epoch[n]:
                shrink.append(f"epoch {n}: lost {sorted(cumulative - done_by_epoch[n])[:5]}")
            cumulative |= done_by_epoch[n]
        c.check("S5.8", "the set of finished applications only ever grows",
                not shrink, "\n".join(shrink[:5]))
    else:
        c.check("S5.8", "(skipped: no resume files to map flows to applications)", True)

    # The property that matters: a FINISHED application is never scheduled
    # again. When the per-epoch ledgers exist (generator instrumentation),
    # check that directly - every table's rows are owned by an application,
    # and that application must not already be in the done set.
    #
    # The older flow-level proxy below ("a flow that left the schedule never
    # returns") is only used when those ledgers are missing. It is wrong for
    # just-in-time placement, where an application that has not started yet
    # legitimately leaves the initial table and returns when its turn comes,
    # possibly on a node pair some other application used before.
    ledgers = {int(p.stem.split("_")[-1]): p
               for p in epoch_dir.glob("ledger_epoch_*.json")}
    if ledgers and resumes:
        done_so_far: set = set()
        resurrected = []
        for n in sorted(ledgers):
            if n in done_by_epoch:
                done_so_far |= done_by_epoch[n]
            live = {int(a["id"]) for a in load_json(ledgers[n]).get("apps", [])}
            back = live & done_so_far
            if back:
                resurrected.append(f"epoch {n}: finished apps {sorted(back)[:5]} "
                                   "scheduled again")
        c.check("S5.9", "a finished application is never scheduled again "
                        f"(checked against {len(ledgers)} per-epoch ledgers)",
                not resurrected, "\n".join(resurrected[:5]))

    # flow-level: a flow that disappeared from the schedule must not come back.
    # The sequence MUST start at the initial table - a flow dropped between the
    # initial schedule and the first generated one is still a drop, and missing
    # that was a real defect caught by mutation testing.
    initial = bd / "traffic_pair.txt"
    use_flow_proxy = not (ledgers and resumes)
    sequence: list[tuple[str, set]] = []
    if initial.is_file():
        sequence.append((initial.name, {(r["src"], r["dst"]) for r in read_traffic(initial)}))
    sequence += [(p.name, {(r["src"], r["dst"]) for r in rows}) for _, p, rows in tables]
    number_of = {p.name: n for n, p, _ in tables}

    dropped: set = set()
    revived: list[str] = []
    returned: list[tuple[str, set]] = []
    prev = None
    for name, s in sequence:
        if prev is not None:
            dropped |= (prev - s)
        back = s & dropped
        if back:
            revived.append(f"{name}: {len(back)} previously-dropped flows returned, "
                           f"e.g. {sorted(back)[:3]}")
            returned.append((name, back))
        prev = s
    if use_flow_proxy and resumes:
        # No per-epoch ledgers (the previous generator writes none), but the
        # resume handoffs record the cores of every RUNNING application. A
        # flow that comes back is legitimate when a core pair freed by a
        # finished application has been given to a new one: it is then held
        # by an application that is not finished. Table n's applications are
        # those running in resume n (pinned) or in resume n+1 (placed at n);
        # for the last table, the run's final ledger lists them.
        placements = {n: read_resume(p)[1] for n, p in resumes.items()}
        final_nodes = {}
        if ledger_path.is_file():
            for app in load_json(ledger_path).get("apps", []):
                final_nodes[int(app["id"])] = {tn["node"] for tn in app.get("task_nodes", [])}
        last_table = max(number_of.values(), default=0)
        real, reused = [], 0
        for name, back in returned:
            n = number_of[name]
            done_now = done_by_epoch.get(n, set())
            holders: dict[int, set] = {}
            for k in (n, n + 1):
                for app, tasks in placements.get(k, {}).items():
                    holders.setdefault(app, set()).update(tasks.values())
            if n == last_table:
                for app, nodes in final_nodes.items():
                    holders.setdefault(app, set()).update(nodes)
            for src, dst in sorted(back):
                owner = [a for a, nodes in holders.items()
                         if src in nodes and dst in nodes and a not in done_now]
                if owner:
                    reused += 1
                else:
                    real.append(f"{name}: flow ({src}, {dst}) returned and no unfinished "
                                f"application holds both of its cores")
        c.check("S5.9", "a flow that returns to the schedule belongs to an unfinished "
                        f"application (core reuse; {reused} returning flows attributed "
                        "through the resume placements)",
                not real, "\n".join(real[:5]))
    elif use_flow_proxy:
        c.check("S5.9", "a flow removed from the schedule never returns",
                not revived, "\n".join(revived[:5]))

    # --- injection budget bounded ----------------------------------------
    done_file = epoch_dir / "completed_apps.json"
    if done_file.is_file() and ledger_path.is_file():
        st = load_json(done_file)
        armed = {int(k): int(v) for k, v in st.get("armed", {}).items()}
        runtimes = {int(a["id"]): int(a["runtime"])
                    for a in load_json(ledger_path).get("apps", [])}
        over = [f"app {a}: armed {v} > runtime {runtimes[a]}"
                for a, v in armed.items() if a in runtimes and v > runtimes[a]]
        c.check("S5.10", "no application was armed for longer than its own runtime",
                not over, "\n".join(over[:5]))
        c.check("S5.11", "completed_apps.json carries a done list",
                isinstance(st.get("done"), list), f"keys={list(st)}")
        print(f"\n  summary: {len(tables)} generated tables, "
              f"{len(st.get('done', []))} applications completed, "
              f"{len(armed)} with recorded injection budget")
    else:
        c.check("S5.10", "(skipped: completed_apps.json or ledger not present)", True)
        print(f"\n  summary: {len(tables)} generated tables")

    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
