#!/usr/bin/env python3
"""Generate the next epoch's complete Noxim traffic table."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TrafficRecord:
    source: int
    destination: int
    pir: float
    por: float


def read_state(path: Path) -> tuple[int, set[int]]:
    with path.open(encoding="utf-8") as state_file:
        state = json.load(state_file)

    cycle = state.get("cycle")
    entities = state.get("entities")
    if not isinstance(cycle, int) or not isinstance(entities, list):
        raise ValueError("state JSON must contain integer cycle and entities list")

    completed = set()
    for entity in entities:
        if not isinstance(entity, dict):
            raise ValueError("each state entity must be an object")
        source = entity.get("source")
        status = entity.get("status")
        if not isinstance(source, int) or status not in {"pending", "active", "completed"}:
            raise ValueError("each entity needs an integer source and valid status")
        if status == "completed":
            completed.add(source)

    return cycle, completed


def read_completed_history(state_path: Path) -> set[int]:
    completed = set()
    for history_path in state_path.parent.glob("runtime_state_epoch_*.json"):
        _, history_completed = read_state(history_path)
        completed.update(history_completed)
    return completed


def read_traffic(path: Path) -> list[TrafficRecord]:
    records = []
    with path.open(encoding="utf-8") as traffic_file:
        for line_number, raw_line in enumerate(traffic_file, 1):
            line = raw_line.strip()
            if not line or line.startswith("%"):
                continue
            fields = line.split()
            if len(fields) < 4:
                raise ValueError(f"{path}:{line_number}: expected at least 4 fields")
            try:
                source = int(fields[0])
                destination = int(fields[1])
                pir = float(fields[2])
                por = float(fields[3])
            except ValueError as error:
                raise ValueError(f"{path}:{line_number}: invalid traffic record") from error
            if source < 0 or destination < 0:
                raise ValueError(f"{path}:{line_number}: node IDs must be non-negative")
            if not 0.0 <= pir <= 1.0 or not 0.0 <= por <= 1.0:
                raise ValueError(f"{path}:{line_number}: PIR and POR must be between 0 and 1")
            records.append(TrafficRecord(source, destination, pir, por))

    if not records:
        raise ValueError(f"{path}: traffic table is empty")
    return records


def write_atomic(path: Path, records: list[TrafficRecord], start: int, end: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            for record in records:
                output.write(
                    f"{record.source} {record.destination} "
                    f"{record.pir:g} {record.por:g} {start} {end} {end + 1}\n"
                )
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--start-cycle", type=int)
    parser.add_argument("--epoch-cycles", required=True, type=int)
    args = parser.parse_args()

    if args.epoch_cycles <= 0:
        parser.error("--epoch-cycles must be positive")

    state_cycle, completed_sources = read_state(args.state)
    completed_sources.update(read_completed_history(args.state))
    start_cycle = state_cycle if args.start_cycle is None else args.start_cycle
    if start_cycle < 0:
        parser.error("--start-cycle must be non-negative")
    end_cycle = start_cycle + args.epoch_cycles

    candidate_records = read_traffic(args.candidate)
    next_records = [
        record for record in candidate_records if record.source not in completed_sources
    ]
    if not next_records:
        raise ValueError("all candidate traffic sources are already completed")

    write_atomic(args.output, next_records, start_cycle, end_cycle)
    print(
        f"generated {args.output} with {len(next_records)} records "
        f"for cycles [{start_cycle}, {end_cycle})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
