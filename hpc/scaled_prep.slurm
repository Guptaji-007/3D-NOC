#!/bin/bash
#SBATCH --job-name=scaled_prep
#SBATCH --output=hpc/scaled_prep_%j.out
#SBATCH --error=hpc/scaled_prep_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=01:00:00
#SBATCH --partition=normal
#
# Step 1 of hpc/submit_scaled.sh: the static mapping, once, and a clean
# results folder for every epoch length. Not meant to be submitted by hand.
set -euo pipefail
cd "${SLURM_SUBMIT_DIR}"
ROOT=$PWD
export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
. hpc/python_env.sh

GRAPH=$ROOT/$P_GRAPH
NAME=$(basename "$GRAPH" .xml)
BIN=$ROOT/PAT-Noxim/PAT_Noxim/bin
MAPDIR=$ROOT/HotSpot-7.0/standard/pair_algorithm
RES=$BIN/results_scaled
BASE_DIR=$RES/${NAME}_static_plan

for m in new_program baseline_program; do
    [ -x "$MAPDIR/$m" ] || { echo "missing $MAPDIR/$m - build it on the login node"; exit 1; }
done

echo "static mapping of $NAME ($(date '+%F %T'))"
( cd "$MAPDIR" && ./new_program "$GRAPH" > /dev/null 2>&1 ) || { echo "static mapper failed"; exit 1; }
mkdir -p "$BASE_DIR"
cp "$MAPDIR/mapping/test_traffic.txt" "$BASE_DIR/traffic_baseline.txt"
cp "$MAPDIR/mapping/task_ledger.json" "$BASE_DIR/task_ledger_baseline.json"
python3 "$BIN/check_horizon.py" "$BASE_DIR/traffic_baseline.txt" \
    "$BASE_DIR/task_ledger_baseline.json" "$P_SIM" | tail -3

# fresh result folders: the array tasks add to them, so nothing old may remain
for E in ${P_EPOCHS//:/ }; do
    rm -rf "${RES:?}/${NAME}_e${E}"
    mkdir -p "$RES/${NAME}_e${E}"
    cp "$BIN/$P_VARIANTS" "$RES/${NAME}_e${E}/variants.txt"
done
echo "prep done ($(date '+%F %T'))"
