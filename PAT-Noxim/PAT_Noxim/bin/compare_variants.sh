#!/bin/bash
# STATIC vs DYNAMIC vs DYNAMIC + JIT + heat (beta = 1), same workload, same seeds.
# (More versions can be compared by listing them in $VARIANTS_FILE.)
#
#   ./compare_variants.sh [sim] [epoch] [graph.xml] [reps]
#
# Each variant is one line of VARIANTS below (or of the file $VARIANTS_FILE):
#     <name> <mapper binary> <generator script> [KEY=VALUE ...]
# The KEY=VALUE pairs are exported for that variant's runs; Noxim passes its
# environment to the generator, which passes it to the mapper, so objective
# settings (MAPPER_JIT, MAPPER_BETA, ...) need no Noxim change.
#
# Before running, build both mappers (from pair_algorithm/):
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#     verify/build_mapper.sh new.cpp new_program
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
GRAPH=${3:-$BASE/HotSpot-7.0/standard/applications/graph3.xml}
GRAPH=$(cd "$(dirname "$GRAPH")" && pwd)/$(basename "$GRAPH")
REPS=${4:-5}
# DIMS=<x>,<y>,<z>: chip size (default 16,8,4). The mappers fix the size at
# compile time, so every mapper in this checkout must be built for it first
# (hpc/build_shape.sh <x> <y> <z>); the static plan's ledger is checked below.
# Noxim is compiled for at most 4 layers (DEFAULT_MESH_DIM_Z).
DIMS=${DIMS:-16,8,4}
IFS=, read -r DX DY DZ <<< "$DIMS"
[ -n "${DZ:-}" ] && [ "$DZ" -le 4 ] || { echo "DIMS=$DIMS: need x,y,z with z <= 4 (Noxim build)"; exit 1; }
NODES=$(( DX * DY * DZ ))
# ARRIVALS=<file> (applications/make_arrivals.py): when each application is
# launched. PAIR's static plans and the run-time mapper inside the loop read
# it from MAPPER_ARRIVALS (exported after the MAPPER_* reset below), so no
# application starts before it arrives. Unset: all at cycle 0. The baseline
# mappers (EXTRA_STATIC) are the published algorithms, unmodified, and know
# nothing of arrivals, so the two cannot be combined.
ARRIVALS=${ARRIVALS:-}
arr_sum=none
if [ -n "$ARRIVALS" ]; then
    [ -f "$ARRIVALS" ] || { echo "no arrivals file $ARRIVALS"; exit 1; }
    ARRIVALS=$(cd "$(dirname "$ARRIVALS")" && pwd)/$(basename "$ARRIVALS")
    arr_sum=$(cksum < "$ARRIVALS" | awk '{print $1}')
fi
ARR_OPT=${ARRIVALS:+--arrivals $ARRIVALS}
if [ -n "$ARRIVALS" ] && [ -n "${EXTRA_STATIC:-}" ]; then
    echo "ARRIVALS and EXTRA_STATIC cannot be combined: the baseline mappers do not"
    echo "read arrival times, so their plans would start applications before they arrive"
    exit 1
fi

read -r -d '' DEFAULT_VARIANTS <<VAR
dynamic       $MAPDIR/baseline_program  generate_epoch_traffic_baseline.py
dynamic_heat  $MAPDIR/new_program       generate_epoch_traffic.py MAPPER_JIT=1 MAPPER_BETA=1
VAR
if [ -n "${VARIANTS_FILE:-}" ]; then VARIANTS=$(sed -e '/^[[:space:]]*#/d' -e '/^[[:space:]]*$/d' "$VARIANTS_FILE"); else VARIANTS=$DEFAULT_VARIANTS; fi   # comments and blank lines dropped

for d in "$BASE"/systemc-3.0.1/lib-*; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done
cd "$BIN" || exit 1
# Two comparisons must never run at once: they share the working files here
# (epoch_traffic/, traffic_*.txt, task_ledger*.json) and would overwrite each
# other's runs. The lock is held until this script exits.
if command -v flock > /dev/null; then
    exec 9> .compare_variants.lock
    flock -n 9 || { echo "another compare_variants.sh is already running in $BIN - wait for it to finish"; exit 1; }
fi
# only the variant lines may set objective options
for v in $(compgen -e | grep '^MAPPER_'); do unset "$v"; done
[ -n "$ARRIVALS" ] && export MAPPER_ARRIVALS=$ARRIVALS

for bin in $(echo "$VARIANTS" | awk 'NF {print $2}' | sort -u); do
    [ -x "$bin" ] || { echo "missing mapper binary $bin - build it first (see header)"; exit 1; }
done

echo "workload : $GRAPH"
echo "arrivals : ${ARRIVALS:-none (all applications at cycle 0)}"
# REUSE_BASELINE=1 keeps the static table from the previous comparison (the
# static mapper runs HotSpot every round, ~20 min on graph3) - only if its
# ledger holds exactly this graph's applications.
baseline_matches() {
    [ -f traffic_baseline.txt ] && [ -f task_ledger_baseline.json ] && python3 - "$GRAPH" <<'PY'
import json, re, sys
# the table belongs to this graph only if every application's runtime (the
# sum of its task weights) matches - a count alone cannot tell graph3 from a
# time-scaled copy of it
runtime = {}
for app, w in re.findall(r'<node\s+title="t(\d+)_\d+"\s+label="[^"(]*\((\d+)\)"', open(sys.argv[1]).read()):
    # the ledger numbers applications from 1, the graph from t0
    runtime[int(app) + 1] = runtime.get(int(app) + 1, 0) + int(w)
ledger = {int(a["id"]): int(a["runtime"]) for a in json.load(open("task_ledger_baseline.json"))["apps"]}
sys.exit(0 if ledger == runtime else 1)
PY
}
# STATIC_ORDER=lpt: the static plan offers applications longest runtime first
# (Graham's rule) instead of in file order. The file-order plan is then also
# made and simulated as an extra row, "static_fileorder", so every version can
# be compared with both plans on the same seeds.
STATIC_ORDER=${STATIC_ORDER:-file}
plan_matches() {   # plan_matches <table> <ledger> <order>: same graph AND same order
    [ -f "$1" ] && [ -f "$2" ] && [ "$(cat "$1.order" 2>/dev/null || echo file)" = "$3" ] \
        && [ "$(cat "$1.arrivals" 2>/dev/null || echo none)" = "$arr_sum" ] \
        && python3 - "$GRAPH" "$2" "$DIMS" <<'PY'
import json, re, sys
runtime = {}
for app, w in re.findall(r'<node\s+title="t(\d+)_\d+"\s+label="[^"(]*\((\d+)\)"', open(sys.argv[1]).read()):
    runtime[int(app) + 1] = runtime.get(int(app) + 1, 0) + int(w)
led = json.load(open(sys.argv[2]))
ledger = {int(a["id"]): int(a["runtime"]) for a in led["apps"]}
mesh = led.get("mesh", {})
dims = "%s,%s,%s" % (mesh.get("gw"), mesh.get("gl"), mesh.get("gh"))
sys.exit(0 if ledger == runtime and dims == sys.argv[3] else 1)
PY
}
make_plan() {   # make_plan <order> <table> <ledger>
    if [ "${REUSE_BASELINE:-0}" = 1 ] && plan_matches "$2" "$3" "$1"; then
        echo "==> static plan ($1 order): reusing $2 (REUSE_BASELINE=1)"
        return 0
    fi
    echo "==> static plan ($1 order)"
    local env_order=""
    [ "$1" = lpt ] && env_order="MAPPER_ORDER=lpt"
    ( cd "$MAPDIR" && env $env_order ./new_program "$GRAPH" >/dev/null 2>&1 ) || { echo "mapper failed"; exit 1; }
    cp "$MAPDIR/mapping/test_traffic.txt" "$2"
    cp "$MAPDIR/mapping/task_ledger.json" "$3"
    echo "$1" > "$2.order"
    echo "$arr_sum" > "$2.arrivals"
}
make_plan "$STATIC_ORDER" traffic_baseline.txt task_ledger_baseline.json
# the mapper must have been built for this chip (hpc/build_shape.sh)
plan_dims=$(python3 -c 'import json,sys; m=json.load(open(sys.argv[1]))["mesh"]; print("%s,%s,%s" % (m["gw"], m["gl"], m["gh"]))' task_ledger_baseline.json)
[ "$plan_dims" = "$DIMS" ] || { echo "ERROR: the PAIR mapper here is built for $plan_dims, not DIMS=$DIMS (run hpc/build_shape.sh)"; exit 1; }
if [ "$STATIC_ORDER" != file ]; then
    make_plan file traffic_fileorder.txt task_ledger_fileorder.json
fi

# EXTRA_STATIC="name:algorithm_dir ...": other mappers' static plans, simulated
# on the same seeds as extra rows "static_<name>" - the PAIR paper's baselines,
# e.g. "onruntime:onruntime_algorithm hybrid_dpso:hybrid_dpso_algorithm". Each
# algorithm_dir is next to pair_algorithm/ and has a built new_program. Their
# TSV edges, node layer and mapping time come from the report they print.
EXTRA_STATIC=${EXTRA_STATIC:-}
graph_sum="$(cksum < "$GRAPH" | awk '{print $1}')@$DIMS"
for spec in $EXTRA_STATIC; do
    name=${spec%%:*}; alg=$BASE/HotSpot-7.0/standard/${spec#*:}
    [ -x "$alg/new_program" ] || { echo "no $alg/new_program - build it first"; exit 1; }
    if [ "${REUSE_BASELINE:-0}" = 1 ] && [ -f "traffic_$name.txt" ] \
        && [ "$(cat "traffic_$name.txt.graph" 2>/dev/null)" = "$graph_sum $arr_sum" ]; then
        echo "==> static plan ($name): reusing traffic_$name.txt (REUSE_BASELINE=1)"
        continue
    fi
    echo "==> static plan ($name)"
    mkdir -p "$alg/mapping"
    ( cd "$alg" && ./new_program "$GRAPH" > /dev/null 2>&1 ) || { echo "$name mapper failed"; exit 1; }
    cp "$alg/mapping/test_traffic.txt" "traffic_$name.txt"
    cp "$(ls "$alg"/mapping/*report_values.txt | head -1)" "report_$name.txt"
    echo "$graph_sum $arr_sum" > "traffic_$name.txt.graph"
done
for spec in $EXTRA_STATIC; do
    awk -v n="$NODES" -v f="traffic_${spec%%:*}.txt" 'NF && $1 !~ /^%/ && ($1 >= n || $2 >= n) {bad=1}
        END {if (bad) {print "ERROR: " f " uses nodes outside the " n "-node chip (build the mappers for DIMS)"; exit 1}}' \
        "traffic_${spec%%:*}.txt" || exit 1
done
# all plans must carry the same traffic (rate x active time), or the rows are
# not comparable - report it loudly rather than compare unequal workloads
for t in traffic_baseline.txt traffic_fileorder.txt $(for spec in $EXTRA_STATIC; do echo "traffic_${spec%%:*}.txt"; done); do
    [ -f "$t" ] || continue
    awk -v f="$t" 'NF && $1 !~ /^%/ {v += $3 * ($6 - $5); if ($6 > h) h = $6}
        END {printf "    %-26s volume %9.1f packets, schedule ends at cycle %d\n", f, v, h}' "$t"
done

HORIZON=$(awk 'NF && $1 !~ /^%/ {if ($6 > m) m = $6} END {print m + 0}' traffic_baseline.txt)
if [ "$SIM" = "auto" ]; then
    # AUTO_SIM_PERCENT: margin after the static schedule ends (default 10 %).
    # Just-in-time runs finish later than static (graph3: up to ~35 %), so
    # comparisons of them use 100 (sim = 2 x horizon, as graph3's 1200/559).
    SIM=$(( HORIZON + HORIZON * ${AUTO_SIM_PERCENT:-10} / 100 + 100 ))
    [ "$SIM" -gt 5000000 ] && { echo "horizon $HORIZON too long for auto; pass an explicit sim"; exit 1; }
fi
if [ "$EPOCH" = "auto" ]; then
    EPOCH=$(( SIM / 50 )); [ "$EPOCH" -lt 100 ] && EPOCH=100
fi
python3 check_horizon.py traffic_baseline.txt task_ledger_baseline.json "$SIM" | tail -3
echo "sim $SIM cycles, epoch $EPOCH, $REPS seeds"

# Extra Noxim options for every run. Default "-clean 0": Noxim's "clean stage"
# stops all packet injection (and drops queued packets) for the last
# clean_stage_time cycles (default 3000) of every 10,000-cycle thermal period,
# i.e. 30 % of any run longer than 7,000 cycles would carry no new traffic.
# Runs shorter than 7,000 cycles (graph3) never reach it, so their results are
# identical either way.
NOXIM_ARGS=${NOXIM_ARGS:--clean 0}
echo "noxim options: $NOXIM_ARGS"
echo "chip: ${DX}x${DY}x${DZ}"

# temperature log of the last run (Noxim writes one line per thermal report,
# every 10,000 cycles), kept per run as temperature.csv
# Also the per-router STEADY-STATE temperatures Noxim computes at the end of a
# run (results/TEMP/RouterTemp*, after "#Steady State Temp."), as router_temp.txt
fresh_temp() { mkdir -p results/TEMP && rm -f results/TEMP/live_temperature.csv results/TEMP/RouterTemp*; }
keep_temp() {
    [ -f results/TEMP/live_temperature.csv ] && cp results/TEMP/live_temperature.csv "$1/temperature.csv"
    local rt
    rt=$(ls -t results/TEMP/RouterTemp* 2>/dev/null | head -1)
    [ -n "$rt" ] && cp "$rt" "$1/router_temp.txt"
    true
}

# OUT_DIR keeps runs with different settings apart (default: variants/,
# which is replaced on every run)
OUT=${OUT_DIR:-variants}
rm -rf "$OUT" && mkdir -p "$OUT/static"
# the exact versions and settings of this comparison, kept with its results
echo "$VARIANTS" > "$OUT/variants.txt"
echo "$DIMS" > "$OUT/dims.txt"      # chip size, for TSV utilisation (compare_variants.py)
if [ -n "$ARRIVALS" ]; then cp "$ARRIVALS" "$OUT/arrivals.txt"; else rm -f "$OUT/arrivals.txt"; fi

# KEEP_FULL=<k>: for the first k seeds, keep EVERY file of each run (all
# per-epoch states and tables, resume files, the run's ledger and log) in
# <run>/full/, laid out like PAT_Noxim/bin so the stage tests and
# audit_values.py can re-check that run afterwards. Default 0: summaries only.
keep_full() {   # keep_full <run dir> <initial table> <log>
    [ "$rep" -le "${KEEP_FULL:-0}" ] || return 0
    rm -rf "$1/full" && mkdir -p "$1/full"
    cp -R epoch_traffic "$1/full/"
    cp "$2" "$1/full/traffic_pair.txt"
    [ -f task_ledger.json ] && cp task_ledger.json "$1/full/task_ledger.json"
    cp "$3" "$1/full/epoch_run.log"
}

for rep in $(seq 1 "$REPS"); do
    # SEED_BASE=1010 gives seeds 1011, 1012, ... (fresh seeds for a
    # confirmation run); default 1000 gives 1001, 1002, ...
    SEED=$(( ${SEED_BASE:-1000} + rep ))
    # RUN_STATIC=0 / PLAIN_CHECK=0 / SKIP_TABLE=1 let a parallel job run only
    # part of a comparison (hpc/submit_scaled.sh); the defaults run all of it
    if [ "${RUN_STATIC:-1}" = 1 ]; then
    echo "==> [seed $SEED] static"
    # The static schedule runs through the epoch loop with a generator that
    # never changes anything, purely so Noxim writes a per-epoch state (with
    # per-tile energy) for it too; reload is atomic, so the table is untouched.
    rm -rf epoch_traffic && mkdir -p epoch_traffic "$OUT/static/seed_$SEED"
    fresh_temp
    ./noxim -dimx $DX -dimy $DY -dimz $DZ -sim "$SIM" -seed "$SEED" $NOXIM_ARGS \
        -traffic table traffic_baseline.txt \
        -traffic_epoch_cycles "$EPOCH" -traffic_epoch_dir epoch_traffic \
        -traffic_epoch_generator keep_table_generator.py > "$OUT/static/seed_$SEED.log" 2>&1
    keep_temp "$OUT/static/seed_$SEED"
    python3 epoch_hotspot.py epoch_traffic --dims "$DIMS" --json "$OUT/static/seed_$SEED/hotspot.json" > /dev/null
    python3 paper_metrics.py --initial task_ledger_baseline.json $ARR_OPT \
        --json "$OUT/static/seed_$SEED/paper.json" > /dev/null
    rm -f task_ledger.json   # the static run has no ledger of its own
    keep_full "$OUT/static/seed_$SEED" traffic_baseline.txt "$OUT/static/seed_$SEED.log"
    if [ "$rep" -eq 1 ] && [ "${PLAIN_CHECK:-1}" = 1 ]; then
        # once: running in epoch chunks must not change the simulation itself
        ./noxim -dimx $DX -dimy $DY -dimz $DZ -sim "$SIM" -seed "$SEED" $NOXIM_ARGS \
            -traffic table traffic_baseline.txt > "$OUT/static_plain_check.log" 2>&1
        A=$(grep -E "Total received flits|Global average delay|Max delay|Total energy" "$OUT/static/seed_$SEED.log")
        B=$(grep -E "Total received flits|Global average delay|Max delay|Total energy" "$OUT/static_plain_check.log")
        if [ "$A" = "$B" ]; then
            echo "    static in epoch mode == plain static (identical results)"
        else
            echo "    WARNING: static in epoch mode differs from plain static:"
            diff <(echo "$A") <(echo "$B") | head -8
        fi
    fi
    if [ "$STATIC_ORDER" != file ]; then
        echo "==> [seed $SEED] static_fileorder"
        rm -rf epoch_traffic && mkdir -p epoch_traffic "$OUT/static_fileorder/seed_$SEED"
        fresh_temp
        ./noxim -dimx $DX -dimy $DY -dimz $DZ -sim "$SIM" -seed "$SEED" $NOXIM_ARGS \
            -traffic table traffic_fileorder.txt \
            -traffic_epoch_cycles "$EPOCH" -traffic_epoch_dir epoch_traffic \
            -traffic_epoch_generator keep_table_generator.py > "$OUT/static_fileorder/seed_$SEED.log" 2>&1
        keep_temp "$OUT/static_fileorder/seed_$SEED"
        python3 epoch_hotspot.py epoch_traffic --dims "$DIMS" --json "$OUT/static_fileorder/seed_$SEED/hotspot.json" > /dev/null
        python3 paper_metrics.py --initial task_ledger_fileorder.json $ARR_OPT \
            --json "$OUT/static_fileorder/seed_$SEED/paper.json" > /dev/null
        rm -f task_ledger.json
        keep_full "$OUT/static_fileorder/seed_$SEED" traffic_fileorder.txt "$OUT/static_fileorder/seed_$SEED.log"
    fi
    for spec in $EXTRA_STATIC; do
        name=${spec%%:*}
        echo "==> [seed $SEED] static_$name"
        rm -rf epoch_traffic && mkdir -p epoch_traffic "$OUT/static_$name/seed_$SEED"
        fresh_temp
        ./noxim -dimx $DX -dimy $DY -dimz $DZ -sim "$SIM" -seed "$SEED" $NOXIM_ARGS \
            -traffic table "traffic_$name.txt" \
            -traffic_epoch_cycles "$EPOCH" -traffic_epoch_dir epoch_traffic \
            -traffic_epoch_generator keep_table_generator.py > "$OUT/static_$name/seed_$SEED.log" 2>&1
        keep_temp "$OUT/static_$name/seed_$SEED"
        python3 epoch_hotspot.py epoch_traffic --dims "$DIMS" --json "$OUT/static_$name/seed_$SEED/hotspot.json" > /dev/null
        python3 paper_metrics.py --report "report_$name.txt" \
            --json "$OUT/static_$name/seed_$SEED/paper.json" > /dev/null
        rm -f task_ledger.json
    done
    fi   # RUN_STATIC

    echo "$VARIANTS" | while read -r NAME MAPPER GEN ENVS; do
        case "$NAME" in ""|\#*) continue ;; esac   # blank or comment line
        mkdir -p "$OUT/$NAME"
        cp traffic_baseline.txt traffic_pair.txt
        cp task_ledger_baseline.json task_ledger.json
        rm -rf epoch_traffic && mkdir -p epoch_traffic
        fresh_temp
        T0=$(date +%s)
        env $ENVS ./noxim -dimx $DX -dimy $DY -dimz $DZ -sim "$SIM" -seed "$SEED" $NOXIM_ARGS \
            -traffic table traffic_pair.txt \
            -traffic_epoch_cycles "$EPOCH" \
            -traffic_epoch_dir epoch_traffic \
            -traffic_epoch_generator "$GEN" \
            -traffic_epoch_ledger task_ledger.json \
            -traffic_epoch_mapper "$MAPPER" \
            -traffic_epoch_graph "$GRAPH" > "$OUT/$NAME/seed_$SEED.log" 2>&1
        echo "wall_seconds $(( $(date +%s) - T0 ))" >> "$OUT/$NAME/seed_$SEED.log"
        # keep what the loop analysis needs, not every table
        mkdir -p "$OUT/$NAME/seed_$SEED"
        keep_temp "$OUT/$NAME/seed_$SEED"
        cp epoch_traffic/arming_log.jsonl epoch_traffic/completed_apps.json \
            "$OUT/$NAME/seed_$SEED/" 2>/dev/null
        LAST=$(ls epoch_traffic/runtime_state_epoch_*.json 2>/dev/null | sort | tail -1)
        [ -n "$LAST" ] && cp "$LAST" "$OUT/$NAME/seed_$SEED/last_state.json"
        python3 epoch_hotspot.py epoch_traffic --dims "$DIMS" --json "$OUT/$NAME/seed_$SEED/hotspot.json" > /dev/null
        # metrics of the two reference papers (TSV edges, node layer, waiting
        # time, mapping time) from the placements this run actually used
        python3 paper_metrics.py --initial task_ledger_baseline.json --epochs epoch_traffic $ARR_OPT \
            --json "$OUT/$NAME/seed_$SEED/paper.json" > /dev/null
        python3 tests/test_stage5_endtoend.py --bin-dir "$BIN" > "$OUT/$NAME/seed_$SEED.invariants" 2>&1
        keep_full "$OUT/$NAME/seed_$SEED" traffic_baseline.txt "$OUT/$NAME/seed_$SEED.log"
        echo "    $NAME: $(grep -c 'Reloaded traffic epoch' "$OUT/$NAME/seed_$SEED.log") reloads, " \
             "invariants $(tail -1 "$OUT/$NAME/seed_$SEED.invariants" | grep -o '[0-9]*/[0-9]*')"
    done
done

echo
[ "${SKIP_TABLE:-0}" = 1 ] || python3 compare_variants.py "$OUT"
