#!/usr/bin/env python3
"""Generate the next epoch's Noxim traffic table from observed delivery.

Joins the static mapping ledger (mapping/task_ledger.json, written by the
pair_algorithm mapper) with Noxim's observed per-flow delivery
(runtime_state_epoch_NNN.json) to decide which applications have actually
finished, then emits a traffic table containing only the unfinished ones,
retimed into the next epoch window.

Completion is decided from measurements only:
  * an edge is delivered when it has received >= --done-fraction of its
    expected packets, or
  * when its received count has not moved for --quiet-epochs consecutive
    epoch boundaries (and something did arrive at some point).
An application is done when every one of its edges is delivered. The set of
done applications is accumulated across the whole state history, so it only
ever grows.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

STATE_RE = re.compile(r"runtime_state_epoch_(\d+)\.json$")


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------

def load_ledger(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        ledger = json.load(handle)

    if not isinstance(ledger.get("apps"), list):
        raise ValueError(f"{path}: missing 'apps' list")

    mesh = ledger.get("mesh") or {}
    total_nodes = mesh.get("total_nodes")
    if not isinstance(total_nodes, int) or total_nodes <= 0:
        raise ValueError(f"{path}: missing mesh.total_nodes")

    for app in ledger["apps"]:
        if not isinstance(app.get("id"), int):
            raise ValueError(f"{path}: app without integer id")
        for edge in app.get("edges", []):
            for key in ("src_node", "dst_node", "pir", "window_on",
                        "window_off", "expected_packets"):
                if key not in edge:
                    raise ValueError(
                        f"{path}: app {app['id']} edge missing '{key}'")
            if not 0 <= edge["src_node"] < total_nodes:
                raise ValueError(f"{path}: src_node {edge['src_node']} out of range")
            if not 0 <= edge["dst_node"] < total_nodes:
                raise ValueError(f"{path}: dst_node {edge['dst_node']} out of range")
    return ledger


def load_state(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        state = json.load(handle)

    if "flows" not in state:
        raise ValueError(
            f"{path}: no 'flows' key (keys={list(state)}). This file came from a "
            "pre-Phase-2 noxim binary; delete the epoch dir and re-run.")
    if not isinstance(state.get("cycle"), int):
        raise ValueError(f"{path}: missing integer 'cycle'")
    return state


def state_history(state_path: Path) -> list[Path]:
    """Every runtime_state file up to and including state_path, in epoch order."""
    current = STATE_RE.search(state_path.name)
    if not current:
        raise ValueError(f"{state_path}: name must be runtime_state_epoch_NNN.json")
    limit = int(current.group(1))

    found = []
    for candidate in state_path.parent.glob("runtime_state_epoch_*.json"):
        match = STATE_RE.search(candidate.name)
        if match and int(match.group(1)) <= limit:
            found.append((int(match.group(1)), candidate))
    return [path for _, path in sorted(found)]


def flow_placed_epoch(ledger: dict) -> dict[tuple[int, int], int]:
    """Earliest epoch at which each flow's current placement was made.

    When a pending application is re-mapped it can land on cores freed by an
    application that already finished, so its (src, dst) key may collide with
    one that carries a completed delivery history. Delivery observed before
    the placement was made belongs to the previous occupant and must not be
    credited to the new one.
    """
    placed: dict[tuple[int, int], int] = {}
    for app in ledger["apps"]:
        epoch = int(app.get("placed_epoch", 0))
        for edge in app["edges"]:
            key = (edge["src_node"], edge["dst_node"])
            placed[key] = max(placed.get(key, 0), epoch)
    return placed


def observed_series(history: list[dict],
                    placed: dict[tuple[int, int], int] | None = None
                    ) -> dict[tuple[int, int], list[int]]:
    """Per flow, the received-packet counts from snapshots where it appeared.

    A flow disappears from runtime_state as soon as its application is
    dropped from the traffic table, because Noxim only reports flows that
    are in the active table. Absence therefore means "no longer measured",
    NOT "zero received" - conflating the two makes a completed application
    look unfinished at the next boundary and reactivates it, which shows up
    as a done/alive oscillation across epochs.

    Snapshots older than a flow's placement epoch are skipped so a re-mapped
    application never inherits the previous occupant's delivery history.
    """
    placed = placed or {}
    series: dict[tuple[int, int], list[int]] = {}
    for state in history:
        epoch = int(state.get("epoch", 0))
        for flow in state["flows"]:
            key = (flow["src"], flow["dst"])
            if epoch < placed.get(key, 0):
                continue
            series.setdefault(key, []).append(int(flow["received_packets"]))
    return series


def cumulative_received(series: dict[tuple[int, int], list[int]]
                        ) -> dict[tuple[int, int], int]:
    """High-water mark per flow. Monotonic by construction, so once a flow
    passes the delivery threshold it can never fall back below it."""
    return {key: max(values) for key, values in series.items() if values}


# --------------------------------------------------------------------------
# completion
# --------------------------------------------------------------------------

def expected_by_flow(ledger: dict) -> dict[tuple[int, int], float]:
    """Expected packets per (src, dst), summed when several edges share a pair."""
    expected: dict[tuple[int, int], float] = {}
    for app in ledger["apps"]:
        for edge in app["edges"]:
            key = (edge["src_node"], edge["dst_node"])
            expected[key] = expected.get(key, 0.0) + float(edge["expected_packets"])
    return expected


def delivered_flows(ledger: dict, series: dict[tuple[int, int], list[int]],
                    received: dict[tuple[int, int], int], done_fraction: float,
                    quiet_epochs: int) -> set[tuple[int, int]]:
    """(src, dst) pairs whose traffic is judged complete, from observation only."""
    expected = expected_by_flow(ledger)

    delivered = set()
    for key, want in expected.items():
        got = received.get(key, 0)

        # rule 0: an edge with no data to send is complete by definition.
        # graph.xml genuinely contains edges with communication volume 0, which
        # give pir = 0 and expected_packets = 0. Without this case neither rule
        # below can ever fire for such a flow (rule 1 needs want > 0, rule 2
        # needs got > 0 but nothing is ever injected), so its application could
        # never be *observed* complete - it could only time out by exhausting
        # its injection budget.
        if want <= 0:
            delivered.add(key)
            continue

        # rule 1: enough of the expected volume arrived (high-water mark, so
        # this stays true for every later epoch once it becomes true)
        if want > 0 and got >= done_fraction * want:
            delivered.add(key)
            continue

        # rule 2: something arrived, then the count stopped moving. Only
        # snapshots where the flow was actually measured are considered.
        samples = series.get(key, [])
        if got > 0 and len(samples) > quiet_epochs:
            tail = samples[-(quiet_epochs + 1):]
            if len(set(tail)) == 1:
                delivered.add(key)
    return delivered


def classify_apps(ledger: dict, delivered: set[tuple[int, int]],
                  received: dict[tuple[int, int], int]) -> dict[int, str]:
    """done    = every edge delivered
       running = at least one edge delivered or partially received
       pending = nothing has arrived on any edge yet

    The done/running split is what Phase 3b relies on: running applications
    keep their existing placement, pending ones may be re-mapped freely.
    """
    status = {}
    for app in ledger["apps"]:
        edges = app["edges"]
        if not edges:
            status[app["id"]] = "done"
            continue
        keys = [(e["src_node"], e["dst_node"]) for e in edges]
        if all(key in delivered for key in keys):
            status[app["id"]] = "done"
        elif any(key in delivered or received.get(key, 0) > 0 for key in keys):
            status[app["id"]] = "running"
        else:
            status[app["id"]] = "pending"
    return status


# --------------------------------------------------------------------------
# emission
# --------------------------------------------------------------------------

def build_rows(ledger: dict, status: dict[int, str], start: int,
               remaining: dict[int, int],
               origin: dict[int, int] | None = None) -> list[tuple]:
    """One row per edge of every still-active application.

    The window is the application's remaining injection budget, not the full
    epoch, so total injected traffic over the run equals pir * runtime - the
    same volume the static traffic table produces.

    It opens at the application's ORIGINAL scheduled start when that start is
    still ahead, and only at the epoch boundary once its turn has passed.
    That keeps the mapper's stagger instead of firing every pending
    application at the same instant.
    """
    origin = origin or {}
    rows = []
    for app in ledger["apps"]:
        app_id = int(app["id"])
        if status.get(app_id) == "done":
            continue
        window = remaining.get(app_id, 0)
        if window <= 0:
            continue
        w_on = max(start, origin.get(app_id, start))
        for edge in app["edges"]:
            rows.append((edge["src_node"], edge["dst_node"],
                         float(edge["pir"]), float(edge["pir"]),
                         w_on, w_on + window, app_id))
    return rows


def check_invariants(rows: list[tuple], ledger: dict, status: dict[int, str],
                     start: int, end: int) -> list[str]:
    total_nodes = ledger["mesh"]["total_nodes"]
    done = {app_id for app_id, state in status.items() if state == "done"}

    errors = []
    if not rows:
        errors.append("no rows to emit (every application is complete)")
    if not start < end:
        errors.append(f"empty epoch window [{start}, {end})")

    for index, (src, dst, pir, por, w_on, w_off, app_id) in enumerate(rows):
        where = f"row {index} (app {app_id})"
        if app_id in done:
            errors.append(f"{where}: belongs to a completed application")
        if not 0 <= src < total_nodes or not 0 <= dst < total_nodes:
            errors.append(f"{where}: node id out of [0,{total_nodes})")
        if not 0.0 <= pir <= 1.0 or not 0.0 <= por <= 1.0:
            errors.append(f"{where}: pir/por outside [0,1]")
        if w_on < start:
            errors.append(f"{where}: window starts at {w_on}, before cycle {start}")
        if not w_on < w_off:
            errors.append(f"{where}: window_on {w_on} >= window_off {w_off}")
    return errors


def load_epoch_state(path: Path) -> tuple[set[int], dict[int, int],
                                          dict[int, int]]:
    """Durable cross-epoch state: which apps finished, and how long each has
    been armed for injection.

    Both have to be durable rather than re-derived from the ledger, because
    the mapper rewrites the ledger each epoch and drops finished applications
    from it. An app that is 'done' would otherwise become invisible to
    classify_apps() on the next boundary, fall back to 'pending', and be
    re-mapped and re-run.

    `origin` is each application's start cycle in the mapper's ORIGINAL
    schedule. The mapper deliberately staggers applications over time, and
    the ledger is rewritten every epoch, so the original start has to be
    preserved here or the stagger is lost and every pending application fires
    at the same epoch boundary.

    `armed` is what bounds total injection. Each application injects for at
    most its own runtime worth of cycles across the whole run, exactly as the
    static traffic table does, so the dynamic run cannot deliver more traffic
    than the workload actually contains.
    """
    if not path.is_file():
        return set(), {}, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        done = {int(x) for x in data.get("done", [])}
        armed = {int(k): int(v) for k, v in data.get("armed", {}).items()}
        origin = {int(k): int(v) for k, v in data.get("origin", {}).items()}
        return done, armed, origin
    except (ValueError, AttributeError) as error:
        raise ValueError(f"{path}: unreadable epoch-state file") from error


def save_epoch_state(path: Path, done: set[int], armed: dict[int, int],
                     origin: dict[int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"done": sorted(done),
                       "armed": {str(k): v for k, v in sorted(armed.items())},
                       "origin": {str(k): v for k, v in sorted(origin.items())}},
                      handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def read_traffic_rows(path: Path) -> list[tuple]:
    """Parse a Noxim traffic table into (src, dst, pir, por, t_on, t_off)."""
    rows = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("%"):
            continue
        fields = line.split()
        if len(fields) < 6:
            raise ValueError(f"{path}:{number}: expected at least 6 fields")
        try:
            rows.append((int(fields[0]), int(fields[1]),
                         float(fields[2]), float(fields[3]),
                         int(fields[4]), int(fields[5])))
        except ValueError as error:
            raise ValueError(f"{path}:{number}: invalid traffic record") from error
    if not rows:
        raise ValueError(f"{path}: traffic table is empty")
    return rows


def write_resume_file(path: Path, ledger: dict, status: dict[int, str],
                      epoch_index: int, remaining: dict[int, int],
                      origin: dict[int, int]) -> None:
    """Line-oriented handoff to the mapper's --resume mode.

        S <app_id> <status> <placed_epoch> <remaining_cycles> <original_start>
        P <app_id> <task_index> <flat_node_id>

    Placements are emitted only for running applications: those are pinned
    exactly where they are so in-flight transfers are never disturbed. Done
    applications release their cores, pending ones are re-mapped freely.

    remaining_cycles is the application's leftover injection budget; the
    mapper uses it as the row's window length so total injected traffic stays
    bounded by pir * runtime.

    original_start is where the mapper first scheduled the application. The
    mapper opens the row at max(epoch_start, original_start), so an app whose
    turn has not come yet keeps waiting instead of being pulled forward into
    the current epoch along with everything else.
    """
    placed_of = {int(a["id"]): int(a.get("placed_epoch", 0)) for a in ledger["apps"]}
    nodes_of = {int(a["id"]): a.get("task_nodes", []) for a in ledger["apps"]}

    with path.open("w", encoding="utf-8") as handle:
        handle.write(f"# epoch {epoch_index}\n")
        for app_id in sorted(status):
            handle.write(f"S {app_id} {status[app_id]} "
                         f"{placed_of.get(app_id, 0)} {remaining.get(app_id, 0)} "
                         f"{origin.get(app_id, 0)}\n")
        for app_id in sorted(status):
            if status[app_id] != "running":
                continue
            for entry in nodes_of.get(app_id, []):
                handle.write(f"P {app_id} {entry['task']} {entry['node']}\n")


def run_mapper(mapper: Path, graph: Path, resume_file: Path, start: int,
               epoch_cycles: int, epoch_index: int) -> Path:
    """Re-run the mapper in resume mode; returns its traffic output path.

    The mapper writes ./mapping/{test_traffic.txt,task_ledger.json} relative
    to its own directory, so it is invoked with that as the working dir.
    """
    import subprocess

    workdir = mapper.resolve().parent
    command = [str(mapper.resolve()), str(graph.resolve()),
               "--resume", str(resume_file.resolve()),
               "--start", str(start),
               "--epoch", str(epoch_cycles),
               "--epoch-index", str(epoch_index)]
    result = subprocess.run(command, cwd=workdir, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"mapper failed ({result.returncode}): {result.stderr.strip()[:400]}")
    produced = workdir / "mapping" / "test_traffic.txt"
    if not produced.is_file():
        raise RuntimeError(f"mapper produced no {produced}")
    return produced


def write_atomic(path: Path, rows: list[tuple]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            for src, dst, pir, por, w_on, w_off, _ in rows:
                # Six fields only - deliberately NO t_period. Noxim evaluates
                # a row as `cycle % t_period` inside (t_on, t_off), so writing
                # an explicit t_period makes the row fire again every period
                # for the rest of the simulation. Omitting it makes load()
                # default t_period past the end of the run, so the row fires
                # exactly once over its window, which is what the static
                # traffic table does.
                output.write(f"{src} {dst} {pir:g} {por:g} {w_on} {w_off}\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


# --------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path,
                        help="mapping/task_ledger.json from the mapper")
    parser.add_argument("--state", required=True, type=Path,
                        help="this epoch's runtime_state_epoch_NNN.json")
    parser.add_argument("--output", required=True, type=Path,
                        help="traffic table to write for the next epoch")
    parser.add_argument("--epoch-cycles", required=True, type=int)
    parser.add_argument("--start-cycle", type=int,
                        help="defaults to the cycle recorded in --state")
    parser.add_argument("--done-fraction", type=float, default=0.9,
                        help="delivered when received >= this fraction of expected")
    parser.add_argument("--quiet-epochs", type=int, default=1,
                        help="delivered when the count is unchanged this many epochs")
    parser.add_argument("--report", type=Path,
                        help="optional JSON dump of per-app status")
    parser.add_argument("--mapper", type=Path,
                        help="path to new_program; when given, the mapper is "
                             "re-run in --resume mode instead of merely "
                             "filtering the existing placement")
    parser.add_argument("--graph", type=Path,
                        help="application XML, required with --mapper")
    parser.add_argument("--epoch-index", type=int,
                        help="epoch number; defaults to the one in --state")
    parser.add_argument("--done-file", type=Path,
                        help="durable set of completed applications; defaults "
                             "to completed_apps.json beside --state")
    args = parser.parse_args()

    if args.mapper and not args.graph:
        parser.error("--graph is required when --mapper is given")

    if args.epoch_cycles <= 0:
        parser.error("--epoch-cycles must be positive")
    if not 0.0 < args.done_fraction <= 1.0:
        parser.error("--done-fraction must be in (0,1]")

    ledger = load_ledger(args.ledger)
    history = [load_state(path) for path in state_history(args.state)]
    if not history:
        parser.error(f"no state files found next to {args.state}")

    start = history[-1]["cycle"] if args.start_cycle is None else args.start_cycle
    if start < 0:
        parser.error("--start-cycle must be non-negative")
    end = start + args.epoch_cycles

    placed = flow_placed_epoch(ledger)
    series = observed_series(history, placed)
    received = cumulative_received(series)
    delivered = delivered_flows(ledger, series, received,
                                args.done_fraction, args.quiet_epochs)
    status = classify_apps(ledger, delivered, received)

    # Durable cross-epoch state. Completed applications are sticky, and each
    # application's armed time is capped at its runtime so the dynamic run
    # injects exactly as much traffic as the static table does.
    done_file = args.done_file or (args.state.parent / "completed_apps.json")
    first_generation = not done_file.is_file()
    known_done, armed, origin = load_epoch_state(done_file)
    runtime_of = {int(a["id"]): int(a["runtime"]) for a in ledger["apps"]}

    # The mapper's own table is live from cycle 0 until this first epoch
    # boundary, so it has already armed every application inside its baseline
    # window. That arming has to be credited here: otherwise each application
    # is granted a fresh full-runtime budget on top of what it already
    # injected, and the dynamic run moves more traffic than the workload
    # contains.
    if first_generation:
        for app in ledger["apps"]:
            app_id = int(app["id"])
            windows = [(int(e["window_on"]), int(e["window_off"]))
                       for e in app["edges"]]
            if not windows:
                continue
            # Credit the app's own arming semantics, not the span of its
            # edge windows: it is armed from its first window_on for at most
            # runtime cycles. Using max(window_off) across staggered edges
            # would over-credit and leave too little budget.
            on_first = min(w for w, _ in windows)
            runtime = runtime_of.get(app_id)
            horizon = (on_first + runtime if runtime is not None
                       else max(o for _, o in windows))
            already = max(0, min(horizon, start) - on_first)
            if already > 0:
                armed[app_id] = already
            # Remember where the mapper originally scheduled this app. The
            # ledger is rewritten every epoch, so this is the only surviving
            # record of the stagger.
            origin[app_id] = on_first

    for app_id in known_done:
        status[app_id] = "done"

    # An application armed for its whole runtime has already injected
    # everything the static workload would have. Without this bound an app
    # whose delivery target is never reached is re-armed every epoch and
    # re-injects its traffic forever.
    for app_id, total in armed.items():
        if app_id in runtime_of and total >= runtime_of[app_id]:
            status[app_id] = "done"

    known_done |= {app_id for app_id, state in status.items() if state == "done"}

    # Each application keeps its ORIGINAL start when that start is still in
    # the future, and is only pulled forward to the epoch boundary once its
    # scheduled time has passed. That preserves the mapper's stagger; arming
    # every pending app at `start` concentrates the whole workload into one
    # burst and is what drove the measured latency regression.
    #
    # The budget is the app's whole remaining runtime rather than one epoch's
    # worth, because the row's window now begins at its own start rather than
    # at this boundary. Only the part of that window which actually falls
    # inside this epoch is charged against the budget - a row whose window
    # lies in the future has not injected anything yet.
    remaining: dict[int, int] = {}
    for app_id, state in list(status.items()):
        if state == "done" or app_id not in runtime_of:
            continue
        budget = max(0, runtime_of[app_id] - armed.get(app_id, 0))
        if budget <= 0:
            status[app_id] = "done"
            known_done.add(app_id)
        else:
            remaining[app_id] = budget

    for app_id, budget in remaining.items():
        w_on = max(start, origin.get(app_id, start))
        elapsed = max(0, min(w_on + budget, end) - max(w_on, start))
        armed[app_id] = armed.get(app_id, 0) + elapsed

    save_epoch_state(done_file, known_done, armed, origin)

    epoch_index = (args.epoch_index if args.epoch_index is not None
                   else int(history[-1].get("epoch", len(history))))
    tally = {name: sum(1 for s in status.values() if s == name)
             for name in ("done", "running", "pending")}

    # Nothing left to arm: every application has now been armed for its full
    # runtime. That is the workload finishing, not a failure, so it gets its
    # own exit code. The caller keeps simulating - in-flight traffic still has
    # to drain - but stops asking for new tables.
    if not remaining:
        print("generate_epoch_traffic: workload complete, nothing left to arm",
              file=sys.stderr)
        return 2

    if args.mapper:
        # Phase 3b: hand the observed state back to the mapper so pending
        # applications are re-placed into the cores that are genuinely free.
        resume_file = args.output.parent / f"resume_epoch_{epoch_index:03d}.txt"
        resume_file.parent.mkdir(parents=True, exist_ok=True)
        write_resume_file(resume_file, ledger, status, epoch_index, remaining,
                          origin)

        try:
            produced = run_mapper(args.mapper, args.graph, resume_file,
                                  start, args.epoch_cycles, epoch_index)
        except RuntimeError as error:
            print(f"generate_epoch_traffic: {error}", file=sys.stderr)
            return 1

        rows = [(s, d, pir, por, on, off, -1)
                for s, d, pir, por, on, off in read_traffic_rows(produced)]
        errors = check_invariants(rows, ledger, {}, start, end)
        if errors:
            for error in errors:
                print(f"generate_epoch_traffic: {error}", file=sys.stderr)
            return 1

        write_atomic(args.output, rows)

        # Adopt the mapper's refreshed ledger so the next epoch sees the new
        # placements (and the new placed_epoch stamps).
        new_ledger = args.mapper.resolve().parent / "mapping" / "task_ledger.json"
        if new_ledger.is_file():
            args.ledger.write_text(new_ledger.read_text(), encoding="utf-8")

        print(f"generated {args.output}: {len(rows)} rows for cycles "
              f"[{start}, {end}) | apps done={tally['done']} "
              f"running={tally['running']} pending={tally['pending']} | "
              f"remapped via {args.mapper.name}")
    else:
        rows = build_rows(ledger, status, start, remaining, origin)

        errors = check_invariants(rows, ledger, status, start, end)
        if errors:
            for error in errors:
                print(f"generate_epoch_traffic: {error}", file=sys.stderr)
            return 1

        write_atomic(args.output, rows)

        print(f"generated {args.output}: {len(rows)} rows for cycles "
              f"[{start}, {end}) | apps done={tally['done']} "
              f"running={tally['running']} pending={tally['pending']} | "
              f"flows delivered={len(delivered)}")

    if args.report:
        with args.report.open("w", encoding="utf-8") as handle:
            json.dump({"cycle": start, "epoch_window": [start, end],
                       "apps": status, "delivered_flows": len(delivered),
                       "rows_emitted": len(rows)}, handle, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
