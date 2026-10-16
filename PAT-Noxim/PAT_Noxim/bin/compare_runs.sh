#!/bin/bash
# Static vs dynamic comparison on an identical workload.
#
#   ./compare_runs.sh [sim_cycles] [epoch_cycles] [graph.xml]
#
# Runs the mapper once for a clean baseline, then simulates the SAME workload
# twice: once with the traffic table fixed for the whole run, once with the
# epoch loop regenerating and re-mapping. Checks invariants, then prints a
# grouped metric comparison with a validity verdict.
set -uo pipefail
# The analysis scripts and the epoch generator (which Noxim runs between
# epochs) need Python 3.8+. With an older python3 every generator call fails,
# Noxim keeps the static table, and the "dynamic" run silently equals static.
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null || {
    echo "ERROR: Python >= 3.8 required, found $(python3 --version 2>&1) at $(command -v python3)."
    echo "       On the cluster: module load anaconda3/2022.10 (or use hpc/*.slurm)."
    exit 1
}

SIM=${1:-auto}
EPOCH=${2:-auto}

BASE=$(cd "$(dirname "$0")/../../.." && pwd)
BIN=$BASE/PAT-Noxim/PAT_Noxim/bin
MAPDIR=$BASE/HotSpot-7.0/standard/pair_algorithm
GRAPH=${3:-$BASE/HotSpot-7.0/standard/applications/graph.xml}
REPS=${4:-5}   # seeded repetitions; injection is probabilistic

for d in "$BASE"/systemc-3.0.1/lib-*; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done

cd "$BIN" || exit 1
echo "workload : $GRAPH"

echo
echo "==> 1/5  baseline mapping"
( cd "$MAPDIR" && ./new_program "$GRAPH" >/dev/null 2>&1 )
cp "$MAPDIR/mapping/test_traffic.txt" traffic_baseline.txt
cp "$MAPDIR/mapping/task_ledger.json" task_ledger_baseline.json
echo "    $(grep -c . traffic_baseline.txt) traffic rows, "\
"$(python3 -c "import json;print(len(json.load(open('task_ledger_baseline.json'))['apps']))") applications"

echo
echo "==> 2/5  schedule horizon"
# The static run keeps the mapper's staggered start times. If its last window
# closes after the simulation ends, static never reaches its later apps, and a
# volume comparison against the dynamic run measures the truncation instead of
# the scheduling. So size the run from the schedule unless told otherwise.
HORIZON=$(python3 -c "
import sys
m=0
for l in open('traffic_baseline.txt'):
    l=l.strip()
    if l and not l.startswith('%'): m=max(m,int(l.split()[5]))
print(m)")
# Guard: some workloads (netrace, for instance) carry task weights in the
# millions, so the mapper's schedule runs to hundreds of millions of cycles.
# Sizing the run to that is not simulatable, so refuse rather than appear to
# hang - a prefix of the workload is the sensible thing to simulate, and both
# arms truncate identically now that the stagger is preserved.
MAX_AUTO_SIM=5000000
if [ "$SIM" = "auto" ]; then
    SIM=$(( HORIZON + HORIZON / 10 + 100 ))
    if [ "$SIM" -gt "$MAX_AUTO_SIM" ]; then
        echo "    REFUSING: the schedule needs $SIM cycles, over the $MAX_AUTO_SIM"
        echo "    ceiling for auto-sizing. Cycle-accurate simulation of that would"
        echo "    take days. Pass an explicit prefix instead, for example:"
        echo "        $0 200000 4000 $GRAPH $REPS"
        exit 1
    fi
    echo "    horizon $HORIZON -> sim $SIM (auto, +10% drain margin)"
fi

# The epoch must scale with the run: a fixed 100 on a long run means tens of
# thousands of mapper invocations, which costs far more than the simulation.
if [ "$EPOCH" = "auto" ]; then
    EPOCH=$(( SIM / 50 ))
    [ "$EPOCH" -lt 100 ] && EPOCH=100
    echo "    epoch auto-sized to $EPOCH (~$(( SIM / EPOCH )) boundaries)"
fi
BOUNDARIES=$(( SIM / EPOCH ))
if [ "$BOUNDARIES" -gt 1000 ]; then
    echo "    WARNING: $BOUNDARIES epoch boundaries, each re-running the mapper."
    echo "    That will dominate runtime; consider a larger epoch."
fi
python3 check_horizon.py traffic_baseline.txt task_ledger_baseline.json "$SIM"
HORIZON_OK=$?
echo "    sim $SIM cycles, epoch $EPOCH"

# Noxim seeds its RNG from time(NULL) by default, so without -seed the two arms
# get different random streams and the difference between them is partly noise.
# Each repetition pins ONE seed and gives it to both arms, which pairs them;
# repeating over seeds then separates a real effect from sampling variation.
rm -rf sweep && mkdir -p sweep

for rep in $(seq 1 "$REPS"); do
    SEED=$(( 1000 + rep ))

    echo
    echo "==> 3/5  [seed $SEED] STATIC run"
    rm -rf results_static && mkdir -p results_static
    ./noxim -dimx 16 -dimy 8 -dimz 4 -sim "$SIM" -seed "$SEED" \
        -traffic table traffic_baseline.txt > static.log 2>&1
    [ -f results/TEMP/live_temperature.csv ] && \
        cp results/TEMP/live_temperature.csv results_static/temp.csv

    echo "==> 4/5  [seed $SEED] DYNAMIC run"
    cp traffic_baseline.txt traffic_pair.txt
    cp task_ledger_baseline.json task_ledger.json
    rm -rf epoch_traffic results_dynamic && mkdir -p epoch_traffic results_dynamic
    ./noxim -dimx 16 -dimy 8 -dimz 4 -sim "$SIM" -seed "$SEED" \
        -traffic table traffic_pair.txt \
        -traffic_epoch_cycles "$EPOCH" \
        -traffic_epoch_dir epoch_traffic \
        -traffic_epoch_generator generate_epoch_traffic.py \
        -traffic_epoch_ledger task_ledger.json \
        -traffic_epoch_mapper "$MAPDIR/new_program" \
        -traffic_epoch_graph "$GRAPH" > dynamic.log 2>&1
    [ -f results/TEMP/live_temperature.csv ] && \
        cp results/TEMP/live_temperature.csv results_dynamic/temp.csv

    echo "    $(grep -c 'Reloaded traffic epoch' dynamic.log) reloads, "\
"$(ls epoch_traffic/traffic_epoch_*.txt 2>/dev/null | wc -l) tables"

    python3 parse_results.py static.log dynamic.log --quiet \
        --json "sweep/rep_$(printf '%02d' "$rep").json" --bin-dir "$BIN"
done

echo
echo "==> 5/5  correctness invariants"
python3 tests/test_stage5_endtoend.py --bin-dir "$BIN" 2>&1 | tail -4
python3 tests/test_stage2_measurement.py --bin-dir "$BIN" 2>&1 | tail -3

echo
echo "==> last repetition, single-run detail"
python3 parse_results.py static.log dynamic.log \
    --static-temp results_static/temp.csv \
    --dynamic-temp results_dynamic/temp.csv \
    --bin-dir "$BIN"

echo
echo "==> aggregate across $REPS seeded repetitions"
python3 aggregate_runs.py sweep/rep_*.json

if [ "$HORIZON_OK" -ne 0 ]; then
    echo
    echo "NOTE: the static schedule was truncated (see step 2/5). Any volume"
    echo "      gap above is explained by that first - re-run with a larger"
    echo "      -sim before reading it as a scheduling difference."
fi
