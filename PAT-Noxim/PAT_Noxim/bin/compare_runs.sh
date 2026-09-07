#!/bin/bash
# Static vs dynamic (epoch + re-mapping) comparison on the same workload.
#
#   ./compare_runs.sh [sim_cycles] [epoch_cycles]
#
# Runs the mapper once for a clean baseline, then simulates the identical
# workload twice: once with the traffic table fixed for the whole run, and
# once with the epoch loop re-mapping unfinished applications each epoch.
set -euo pipefail

SIM=${1:-20000}
EPOCH=${2:-100}

BASE=$(cd "$(dirname "$0")/../../.." && pwd)
BIN=$BASE/PAT-Noxim/PAT_Noxim/bin
MAPDIR=$BASE/HotSpot-7.0/standard/pair_algorithm
GRAPH=$BASE/HotSpot-7.0/standard/applications/graph.xml

# SystemC lib dir differs per machine (linux64 / linuxaarch64); pick what exists.
for d in "$BASE"/systemc-3.0.1/lib-*; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done

cd "$BIN"

echo "==> mapping baseline"
( cd "$MAPDIR" && ./new_program "$GRAPH" >/dev/null )
cp "$MAPDIR/mapping/test_traffic.txt" traffic_baseline.txt
cp "$MAPDIR/mapping/task_ledger.json" task_ledger_baseline.json
echo "    $(wc -l < traffic_baseline.txt) traffic rows"

echo "==> static run ($SIM cycles, fixed traffic table)"
rm -rf results_static && mkdir -p results_static
./noxim -dimx 16 -dimy 8 -dimz 4 -sim "$SIM" \
    -traffic table traffic_baseline.txt > static.log 2>&1 || true
[ -f results/TEMP/live_temperature.csv ] && \
    cp results/TEMP/live_temperature.csv results_static/temp.csv || true

echo "==> dynamic run ($SIM cycles, epoch $EPOCH, mapper in the loop)"
cp traffic_baseline.txt traffic_pair.txt
cp task_ledger_baseline.json task_ledger.json
rm -rf epoch_traffic results_dynamic && mkdir -p epoch_traffic results_dynamic
./noxim -dimx 16 -dimy 8 -dimz 4 -sim "$SIM" \
    -traffic table traffic_pair.txt \
    -traffic_epoch_cycles "$EPOCH" \
    -traffic_epoch_dir epoch_traffic \
    -traffic_epoch_generator generate_epoch_traffic.py \
    -traffic_epoch_ledger task_ledger.json \
    -traffic_epoch_mapper "$MAPDIR/new_program" \
    -traffic_epoch_graph "$GRAPH" > dynamic.log 2>&1 || true
[ -f results/TEMP/live_temperature.csv ] && \
    cp results/TEMP/live_temperature.csv results_dynamic/temp.csv || true

echo "==> invariants"
python3 verify_epoch_run.py || echo "    (invariant check FAILED - see above)"

echo
python3 parse_results.py static.log dynamic.log \
    --static-temp results_static/temp.csv \
    --dynamic-temp results_dynamic/temp.csv \
    --ledger task_ledger.json
