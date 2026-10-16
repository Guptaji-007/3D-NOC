#!/bin/bash
# Verify every implementation step against the previous algorithm, in order.
# Algorithm level only - no Noxim needed; takes minutes, not hours.
#
#   verify/run_all_steps.sh [graph.xml] [epoch]        (run from pair_algorithm/)
#
#   step 0  restructured objective reproduces the old mapper byte-for-byte
#   step 1  no application ever disappears; only live work is charged
#   step 2  just-in-time placement: nothing placed early, nothing lost
#   step 3  measured heat reaches the mapper intact; no effect at beta = 0
#   step 4  beta > 0 steers placement to cooler tiles without breaking anything
#   step 6  a shorter epoch places more applications live
#   step 7  neighbourhood-aware heat; the hot-tile gate keeps new apps off hot tiles
#   step 8  gamma > 0 steers placement away from congested routers
#   step 9  fill: an app that would wait for a compact region is placed in a
#           looser one instead, whenever the chip has enough free cores
#   all on  every term together still conserves volume and completes
#
# Quick mode: STATIC_FROM=<dir> reuses an existing static table instead of
# running the static mapper twice in step 0 (HotSpot, ~20 min per run on graph3):
#   STATIC_FROM=../../../PAT-Noxim/PAT_Noxim/bin verify/run_all_steps.sh ../applications/graph3.xml
#
# Stops at the first step that fails. The Noxim-level comparison (latency,
# energy, hot spots, overhead) is PAT_Noxim/bin/compare_variants.sh.
set -u
cd "$(dirname "$0")/.." || exit 1
GRAPH=${1:-../applications/graph3.xml}
EPOCH=${2:-100}
NAME=$(basename "$GRAPH" .xml)
GEN=../../../PAT-Noxim/PAT_Noxim/bin
H=verify_out/harness/$NAME
BASE=verify_out/step0/$NAME/static_baseline

step() { echo; echo "################ $1"; }
fail() { echo; echo "STOPPED: $1 failed - fix it before moving to the next step."; exit 1; }

step "STEP 0  identity"
verify/verify_step0_identity.sh "$GRAPH" || fail "step 0"
export SKIP_BUILD=1

harness() {   # harness <name> <mapper> <generator> [extra harness args...]
    local name=$1 mapper=$2 gen=$3; shift 3
    python3 verify/epoch_harness.py --graph "$GRAPH" --baseline-dir "$BASE" \
        --mapper "./$mapper" --generator "$GEN/$gen" --epoch "$EPOCH" \
        --out "$H/$name" "$@" || fail "harness run '$name'"
}

step "STEP 1  application tracking (vs previous algorithm)"
harness prev  baseline_program generate_epoch_traffic_baseline.py
harness step1 new_program      generate_epoch_traffic.py
python3 verify/verify_step1_tracking.py "$H/step1" --prev "$H/prev" || fail "step 1"

step "STEP 2  just-in-time placement (vs step 1)"
harness jit new_program generate_epoch_traffic.py --env MAPPER_JIT=1
python3 verify/verify_step2_jit.py "$H/jit" --nojit "$H/step1"
rc=$?
if [ $rc -eq 3 ]; then
    echo
    echo "Steps 0-1 PASSED for $NAME. Steps 2-4 are not applicable to this workload"
    echo "(no application starts late enough to wait). Run them on graph3.xml:"
    echo "    verify/run_all_steps.sh ../applications/graph3.xml $EPOCH"
    exit 0
fi
[ $rc -eq 0 ] || fail "step 2"

# a hot region the heat term can react to (x 0-7, y 0-3, all layers)
step "STEP 3  measured heat"
harness jit_hot_b0 new_program generate_epoch_traffic.py --env MAPPER_JIT=1 --hotspot 0,7,0,3
python3 verify/verify_step3_heat.py "$H/jit_hot_b0" --mapper ./new_program --graph "$GRAPH" || fail "step 3"

step "STEP 4  heat-aware placement"
harness jit_hot_b5 new_program generate_epoch_traffic.py --env MAPPER_JIT=1 --env MAPPER_BETA=5 --hotspot 0,7,0,3
python3 verify/verify_step4_beta.py --mapper ./new_program --baseline-mapper ./baseline_program \
    --graph "$GRAPH" --ledger "$BASE/task_ledger.json" \
    --run-beta0 "$H/jit_hot_b0" --run-beta "$H/jit_hot_b5" || fail "step 4"

LEDGER="$BASE/task_ledger.json"

step "STEP 6  live placement vs epoch length"
SHORT=$(( EPOCH / 2 ))
harness jit_short new_program generate_epoch_traffic.py --env MAPPER_JIT=1 --epoch "$SHORT"
python3 verify/verify_step6_live.py "$H/jit" "$H/jit_short" || fail "step 6"

step "STEP 7  neighbourhood heat + hot-tile gate"
python3 verify/verify_step7_neighbourhood.py --mapper ./new_program --graph "$GRAPH" \
    --ledger "$LEDGER" --generator "$GEN/generate_epoch_traffic.py" || fail "step 7"

step "STEP 8  congestion term"
python3 verify/verify_step8_congestion.py --mapper ./new_program --graph "$GRAPH" \
    --ledger "$LEDGER" --run "$H/jit_hot_b0" || fail "step 8"

step "STEP 9  fill instead of defer (vs the same settings without fill)"
python3 verify/verify_step9_fill.py --mapper ./new_program --graph "$GRAPH" \
    --baseline-dir "$BASE" --generator "$GEN/generate_epoch_traffic.py" \
    --epoch "$SHORT" --out "$H/fill" --env MAPPER_JIT=1 --env MAPPER_BETA=1 \
    --env MAPPER_HEAT_GATE=0.9 --env MAPPER_GAMMA=1 || fail "step 9"

step "ALL TERMS ON  end-to-end"
harness all_on new_program generate_epoch_traffic.py --epoch "$SHORT" --hotspot 0,7,0,3 \
    --env MAPPER_JIT=1 --env MAPPER_BETA=1 --env MAPPER_GAMMA=1 --env MAPPER_FILL=1 \
    --env MAPPER_HEAT_LATERAL=0.5 --env MAPPER_HEAT_VERTICAL=0.5 --env MAPPER_HEAT_GATE=0.9
python3 verify/verify_step1_tracking.py "$H/all_on" || fail "all terms on"

echo
echo "ALL STEPS PASSED for $NAME. Next: the Noxim-level comparison,"
echo "    cd ../../../PAT-Noxim/PAT_Noxim/bin && ./compare_variants.sh auto 100 <graph> 5"
