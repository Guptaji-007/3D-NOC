#!/usr/bin/env python3
"""STAGE 3b - the C++ resume path (apply_resume_state / pair_algorithm_resume).

Everything else verifies that the *generator asked* for the right thing. This
verifies the *mapper actually did it*, by driving new_program through its
--resume CLI with a hand-built handoff file and asserting on what it produces.

The critical property is pinning: an application reported `running` must come
back placed on exactly the cores the handoff named. A bug that silently
relocated live work would pass every other test in this suite, because every
other test only reads the generator's side of the conversation.

    python3 test_stage3b_resume_mapper.py [--mapper <path to new_program>]
                                          [--graph <path to graph.xml>]

Needs the built mapper; reports SKIPPED if absent. It backs up and restores
mapping/ so it does not clobber your current run's artifacts.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Checker, read_traffic  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
DEF_MAPPER = ROOT / "HotSpot-7.0/standard/pair_algorithm/new_program"
DEF_GRAPH = ROOT / "HotSpot-7.0/standard/applications/graph.xml"

START = 5000      # resume start cycle
EPOCH = 120       # epoch length
EPOCH_IDX = 7     # epoch index stamped into placed_epoch


def run_mapper(mapper: Path, graph: Path, extra: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([str(mapper), str(graph), *extra],
                          cwd=mapper.parent, capture_output=True, text=True, timeout=900)


def load_outputs(workdir: Path):
    ledger = json.loads((workdir / "mapping" / "task_ledger.json").read_text())
    rows = read_traffic(workdir / "mapping" / "test_traffic.txt")
    return ledger, rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapper", type=Path, default=DEF_MAPPER)
    ap.add_argument("--graph", type=Path, default=DEF_GRAPH)
    args = ap.parse_args()

    c = Checker("STAGE 3b", "C++ resume path: does the mapper honour the handoff?")
    if not args.mapper.is_file():
        c.skip(f"{args.mapper} not built - run ./new.sh first")
        return c.report()
    if not args.graph.is_file():
        c.skip(f"{args.graph} not found")
        return c.report()

    workdir = args.mapper.parent
    mapping = workdir / "mapping"
    backup = None
    try:
        # ---------- preserve whatever is currently in mapping/ -----------
        if mapping.is_dir():
            backup = Path(tempfile.mkdtemp()) / "mapping"
            shutil.copytree(mapping, backup)

        # ---------- baseline: a normal (non-resume) mapping --------------
        r0 = run_mapper(args.mapper, args.graph, [])
        if r0.returncode != 0 or not (mapping / "task_ledger.json").is_file():
            c.check("R0", "baseline mapping run succeeds", False,
                    f"rc={r0.returncode} {r0.stderr[-300:]}")
            return c.report()
        c.check("R0", "baseline (non-resume) mapping run succeeds", True)
        base_ledger, _ = load_outputs(workdir)
        base_apps = base_ledger["apps"]
        if len(base_apps) < 3:
            c.skip(f"need >=3 mapped applications to build a scenario, got {len(base_apps)}")
            return c.report()

        # ---------- build a handoff: 1/3 done, 1/3 running, 1/3 pending ---
        ids = [int(a["id"]) for a in base_apps]
        third = max(1, len(ids) // 3)
        done_ids = set(ids[:third])
        running_ids = set(ids[third:2 * third])
        pending_ids = set(ids[2 * third:])
        by_id = {int(a["id"]): a for a in base_apps}

        pinned: dict[int, dict[int, int]] = {
            i: {int(t["task"]): int(t["node"]) for t in by_id[i]["task_nodes"]}
            for i in running_ids}
        remaining = {i: 90 for i in running_ids}
        remaining.update({i: 60 for i in pending_ids})

        lines = [f"# test handoff, epoch {EPOCH_IDX}"]
        for i in sorted(ids):
            st = "done" if i in done_ids else ("running" if i in running_ids else "pending")
            prior = int(by_id[i].get("placed_epoch", 0))
            lines.append(f"S {i} {st} {prior} {remaining.get(i, 0)}")
        for i in sorted(running_ids):
            for t, node in sorted(pinned[i].items()):
                lines.append(f"P {i} {t} {node}")
        resume_file = workdir / "_test_resume.txt"
        resume_file.write_text("\n".join(lines) + "\n")

        # ---------- run in resume mode -----------------------------------
        r1 = run_mapper(args.mapper, args.graph,
                        ["--resume", str(resume_file), "--start", str(START),
                         "--epoch", str(EPOCH), "--epoch-index", str(EPOCH_IDX)])
        c.check("R1", "resume-mode run exits successfully",
                r1.returncode == 0, f"rc={r1.returncode} {r1.stderr[-300:]}")
        if r1.returncode != 0:
            return c.report()

        ledger, rows = load_outputs(workdir)
        out_by_id = {int(a["id"]): a for a in ledger["apps"]}

        # ---------- completed applications are gone ----------------------
        leaked = sorted(done_ids & set(out_by_id))
        c.check("R2", f"finished applications are absent from the new ledger "
                      f"({len(done_ids)} marked done)",
                not leaked, f"still present: {leaked[:10]}")

        # A finished application's CORES may legitimately be reused: it released
        # them, and a pending application can be re-mapped onto them. That gives
        # an identical (src,dst) key belonging to a different application, so
        # comparing raw node pairs would wrongly flag correct behaviour. The
        # real invariant is ownership: every emitted row must belong to an
        # application that is present in the output ledger.
        owned = {(e["src_node"], e["dst_node"])
                 for a in ledger["apps"] for e in a["edges"]}
        orphans = sorted({(r["src"], r["dst"]) for r in rows} - owned)
        c.check("R3", "every emitted row belongs to an application in the output "
                      "ledger (no orphaned traffic)",
                not orphans, f"orphaned rows: {orphans[:5]}")

        # Core reuse is expected; assert it is handled safely rather than absent.
        done_edges = {(e["src_node"], e["dst_node"])
                      for i in done_ids for e in by_id[i]["edges"]}
        reused = sorted({(r["src"], r["dst"]) for r in rows} & done_edges)
        owner_of = {(e["src_node"], e["dst_node"]): int(a["id"])
                    for a in ledger["apps"] for e in a["edges"]}
        stale = [pair for pair in reused
                 if int(out_by_id[owner_of[pair]].get("placed_epoch", -1)) != EPOCH_IDX]
        c.check("R3b", f"every reused (src,dst) pair belongs to a freshly re-placed "
                       f"application stamped placed_epoch={EPOCH_IDX} "
                       f"({len(reused)} pairs reused from finished apps)",
                not stale,
                "a reused pair owned by an app NOT stamped this epoch would let "
                "the generator credit it with the previous occupant's delivery "
                f"history: {stale[:5]}")
        if reused:
            print(f"    note: {len(reused)} (src,dst) pair(s) freed by finished "
                  f"applications were reused by re-placed ones, e.g. {reused[:4]}. "
                  "This is correct core reuse; placed_epoch is what stops the new "
                  "owner inheriting the old delivery history.")

        # ---------- THE pinning check ------------------------------------
        moved = []
        missing = []
        for i in sorted(running_ids):
            if i not in out_by_id:
                missing.append(i)
                continue
            got = {int(t["task"]): int(t["node"]) for t in out_by_id[i]["task_nodes"]}
            if got != pinned[i]:
                diffs = [f"task {t}: asked {pinned[i].get(t)} got {got.get(t)}"
                         for t in set(pinned[i]) | set(got) if pinned[i].get(t) != got.get(t)]
                moved.append(f"app {i}: {'; '.join(diffs[:3])}")
        c.check("R4", f"every running application is still in the ledger "
                      f"({len(running_ids)} pinned)",
                not missing, f"dropped: {missing[:10]}")
        c.check("R5", "RUNNING APPLICATIONS ARE PINNED to the exact cores "
                      "named in the handoff",
                not moved, "\n".join(moved[:5]))

        # ---------- mesh exclusivity in the produced placement -----------
        owner = defaultdict(list)
        for a in ledger["apps"]:
            for t in a["task_nodes"]:
                owner[int(t["node"])].append(f"app{a['id']}.task{t['task']}")
        double = {n: w for n, w in owner.items() if len(w) > 1}
        c.check("R6", "no core hosts two tasks after re-mapping",
                not double, "; ".join(f"node {n} <- {w}" for n, w in list(double.items())[:5]))

        # a re-placed application must not land on a pinned core
        pinned_nodes = {n for m in pinned.values() for n in m.values()}
        intruders = []
        for a in ledger["apps"]:
            i = int(a["id"])
            if i in running_ids:
                continue
            for t in a["task_nodes"]:
                if int(t["node"]) in pinned_nodes:
                    intruders.append(f"app {i} task {t['task']} on pinned node {t['node']}")
        c.check("R7", "a re-mapped application never lands on a pinned core",
                not intruders, "\n".join(intruders[:5]))

        # ---------- window plumbing --------------------------------------
        bad_start = [r["line"] for r in rows if r["on"] != START]
        c.check("R8", f"every emitted row starts at the resume cycle ({START})",
                not bad_start, f"{len(bad_start)} rows differ, e.g. line {bad_start[0]}"
                if bad_start else "")

        bad_len = []
        for a in ledger["apps"]:
            i = int(a["id"])
            want = remaining.get(i, EPOCH) or EPOCH
            for e in a["edges"]:
                got = e["window_off"] - e["window_on"]
                if got != want:
                    bad_len.append(f"app {i}: window {got} cycles, handoff budget {want}")
        c.check("R9", "each row's window length equals that application's "
                      "remaining injection budget",
                not bad_len, "\n".join(bad_len[:5]))

        six = [r["line"] for r in rows if r["nfields"] != 6]
        c.check("R10", "resume output rows have exactly 6 fields (no t_period)",
                not six, f"lines {six[:5]}")

        # ---------- placed_epoch stamping --------------------------------
        bad_pin_epoch = [i for i in running_ids if i in out_by_id
                         and int(out_by_id[i].get("placed_epoch", -1))
                         != int(by_id[i].get("placed_epoch", 0))]
        c.check("R11", "pinned applications keep their original placed_epoch",
                not bad_pin_epoch, f"changed: {bad_pin_epoch[:10]}")

        replaced = [i for i in pending_ids if i in out_by_id]
        bad_new_epoch = [i for i in replaced
                         if int(out_by_id[i].get("placed_epoch", -1)) != EPOCH_IDX]
        c.check("R12", f"re-mapped applications are stamped placed_epoch="
                       f"{EPOCH_IDX} ({len(replaced)} were re-placed)",
                not bad_new_epoch, f"wrong stamp: {bad_new_epoch[:10]}")

        # ---------- determinism ------------------------------------------
        first = (mapping / "task_ledger.json").read_text()
        r2 = run_mapper(args.mapper, args.graph,
                        ["--resume", str(resume_file), "--start", str(START),
                         "--epoch", str(EPOCH), "--epoch-index", str(EPOCH_IDX)])
        second = (mapping / "task_ledger.json").read_text()
        c.check("R13", "resume mode is deterministic (same handoff -> same ledger)",
                r2.returncode == 0 and first == second,
                "ledger differed between two identical runs")

        # ---------- robustness: malformed handoff ------------------------
        bad = workdir / "_test_resume_bad.txt"
        bad.write_text(f"S 999999 running 0 50\nP 999999 0 99999\n"
                       f"S {sorted(ids)[0]} pending 0 50\n")
        r3 = run_mapper(args.mapper, args.graph,
                        ["--resume", str(bad), "--start", str(START),
                         "--epoch", str(EPOCH), "--epoch-index", str(EPOCH_IDX)])
        c.check("R14", "an unknown app id and an out-of-range node in the handoff "
                       "do not crash the mapper",
                r3.returncode == 0, f"rc={r3.returncode} {r3.stderr[-300:]}")

        missing_file = run_mapper(args.mapper, args.graph,
                                  ["--resume", str(workdir / "_does_not_exist.txt"),
                                   "--start", str(START), "--epoch", str(EPOCH)])
        c.check("R15", "a missing handoff file is refused (non-zero exit), "
                       "not silently treated as empty",
                missing_file.returncode != 0, f"rc={missing_file.returncode}")

        print(f"\n  scenario: {len(done_ids)} done, {len(running_ids)} running/pinned, "
              f"{len(pending_ids)} pending -> {len(ledger['apps'])} apps in output, "
              f"{len(rows)} traffic rows")

    finally:
        for f in (workdir / "_test_resume.txt", workdir / "_test_resume_bad.txt"):
            f.unlink(missing_ok=True)
        if backup is not None:
            shutil.rmtree(mapping, ignore_errors=True)
            shutil.copytree(backup, mapping)
            shutil.rmtree(backup.parent, ignore_errors=True)

    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
