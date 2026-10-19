#!/bin/bash
#SBATCH --job-name=scaled_run
#SBATCH --output=hpc/scaled_run_%A_%a.out
#SBATCH --error=hpc/scaled_run_%A_%a.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=01:00:00
#SBATCH --partition=normal
#
# Step 2 of hpc/submit_scaled.sh: ONE simulation (one epoch length, one seed,
# one version), in a private copy of the working folders. Not meant to be
# submitted by hand.
#
# Task number -> (epoch, seed, version):
#   per epoch length there are SEEDS x (versions + 1) tasks; within those,
#   per seed there is the static run (version 0) and then each version.
set -euo pipefail
cd "${SLURM_SUBMIT_DIR}"
ROOT=$PWD
export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
. hpc/python_env.sh

T=${SLURM_ARRAY_TASK_ID:?}
BIN=$ROOT/PAT-Noxim/PAT_Noxim/bin
GRAPH=$ROOT/$P_GRAPH
NAME=$(basename "$GRAPH" .xml)
LINES=()
while IFS= read -r line; do
    [ -n "$(echo "$line" | tr -d '[:space:]')" ] && LINES+=("$line")
done < "$BIN/$P_VARIANTS"
NV=${#LINES[@]}
read -r -a EP <<< "${P_EPOCHS//:/ }"
PER_EPOCH=$(( P_SEEDS * (NV + 1) ))
E=${EP[$(( T / PER_EPOCH ))]}
R=$(( T % PER_EPOCH ))
SEED_INDEX=$(( R / (NV + 1) ))          # 0 .. SEEDS-1
V=$(( R % (NV + 1) ))                   # 0 = static, 1.. = variant lines
SEED=$(( P_SEED_BASE + 1 + SEED_INDEX ))
if [ "$V" = 0 ]; then WHAT=static; else WHAT=$(echo "${LINES[$((V - 1))]}" | awk '{print $1}'); fi
echo "task $T: epoch $E, seed $SEED, $WHAT ($(date '+%F %T') on $(hostname))"

# --- private working folders -----------------------------------------------
# Noxim writes its thermal-model files, epoch states and logs into bin/, and
# the mapper writes into pair_algorithm/mapping/, so each task gets copies;
# read-only parts (SystemC, the workload) are shared through links.
WS=$ROOT/hpc_work/${SLURM_ARRAY_JOB_ID}_${T}
rm -rf "${WS:?}" && mkdir -p "$WS/PAT-Noxim/PAT_Noxim" "$WS/HotSpot-7.0/standard/pair_algorithm/mapping"
ln -s "$ROOT/systemc-3.0.1" "$WS/systemc-3.0.1"
ln -s "$ROOT/HotSpot-7.0/standard/applications" "$WS/HotSpot-7.0/standard/applications"
mkdir -p "$WS/PAT-Noxim/PAT_Noxim/bin"
( cd "$BIN" && tar cf - --exclude='./results*' --exclude='./epoch_traffic' \
      --exclude='./sweep' --exclude='./variants' --exclude='./__pycache__' . ) \
    | ( cd "$WS/PAT-Noxim/PAT_Noxim/bin" && tar xf - )
cp "$ROOT/HotSpot-7.0/standard/pair_algorithm/new_program" \
   "$ROOT/HotSpot-7.0/standard/pair_algorithm/baseline_program" \
   "$WS/HotSpot-7.0/standard/pair_algorithm/"
WBIN=$WS/PAT-Noxim/PAT_Noxim/bin
cp "$BIN/results_scaled/${NAME}_static_plan/traffic_baseline.txt" \
   "$BIN/results_scaled/${NAME}_static_plan/task_ledger_baseline.json" "$WBIN/"

# this task's single version (none for the static task)
if [ "$V" = 0 ]; then : > "$WBIN/one_variant.txt"; else echo "${LINES[$((V - 1))]}" > "$WBIN/one_variant.txt"; fi

# --- the run -----------------------------------------------------------------
# the plain-static control check once per epoch length (first seed), every
# file kept for the first seed (the audit), summaries only for the others
cd "$WBIN"
OUT_DIR=part REUSE_BASELINE=1 SKIP_TABLE=1 SEED_BASE=$(( SEED - 1 )) \
    RUN_STATIC=$([ "$V" = 0 ] && echo 1 || echo 0) \
    PLAIN_CHECK=$([ "$SEED_INDEX" = 0 ] && echo 1 || echo 0) \
    KEEP_FULL=$([ "$SEED_INDEX" = 0 ] && echo 1 || echo 0) \
    VARIANTS_FILE=$WBIN/one_variant.txt \
    ./compare_variants.sh "$P_SIM" "$E" "$GRAPH" 1

# --- hand the results over -----------------------------------------------------
DEST=$BIN/results_scaled/${NAME}_e${E}
for d in part/*/; do
    v=$(basename "$d")
    [ -n "$(ls -A "$d")" ] || continue          # empty static/ of a variant task
    mkdir -p "$DEST/$v"
    cp -R "$d". "$DEST/$v/"
done
[ -f part/static_plain_check.log ] && cp part/static_plain_check.log "$DEST/"
cd "$ROOT"
rm -rf "${WS:?}"
echo "task $T done ($(date '+%F %T'))"
