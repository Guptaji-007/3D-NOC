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

echo
echo "ALL STEPS PASSED for $NAME. Next: the Noxim-level comparison,"
echo "    cd ../../../PAT-Noxim/PAT_Noxim/bin && ./compare_variants.sh auto 100 <graph> 5"
