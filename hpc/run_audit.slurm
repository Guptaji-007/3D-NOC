#!/bin/bash
#SBATCH --job-name=noc_audit
#SBATCH --output=hpc/audit_%j.out
#SBATCH --error=hpc/audit_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=03:00:00
#SBATCH --partition=normal
#
# PHASE 1: prove the values. Runs the comparison on graph3 with every file of
# every run kept, then checks each value of the results table a second,
# independent way (PAT_Noxim/bin/audit_values.py, checks V0-V8).
#
# On the login node first (Noxim and the mapper changed, and the compute nodes
# cannot compile):
#     cd ~/3D-NOC/PAT-Noxim/PAT_Noxim/bin && make -j4
#     cd ~/3D-NOC/HotSpot-7.0/standard/pair_algorithm
#     export CPATH="$HOME/.local/include" LIBRARY_PATH="$HOME/.local/lib"
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#     verify/build_mapper.sh new.cpp new_program
# then, from ~/3D-NOC:
#     sbatch hpc/run_audit.slurm                     # graph3, 3 seeds, epoch 50
#     sbatch hpc/run_audit.slurm <graph.xml> <seeds> <sim> <epoch>
#
# Report: PAT-Noxim/PAT_Noxim/bin/results_audit/<graph>_e<epoch>_audit.txt

set -e
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
[ -d PAT-Noxim ] || { echo "run from the 3D_NoC directory: sbatch hpc/run_audit.slurm"; exit 1; }
ROOT=$PWD

export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

. hpc/python_env.sh

GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
SEEDS=${2:-3}
SIM=${3:-1200}
EPOCH=${4:-50}
case "$GRAPH" in /*) ;; *) GRAPH=$ROOT/$GRAPH ;; esac
NAME=$(basename "$GRAPH" .xml)
BIN=$ROOT/PAT-Noxim/PAT_Noxim/bin
MAPDIR=$ROOT/HotSpot-7.0/standard/pair_algorithm
for d in "$ROOT"/systemc-3.0.1/lib-*; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done

# the binaries must include this phase's changes
stale=""
[ "$BIN/noxim" -nt "$ROOT/PAT-Noxim/PAT_Noxim/src/NoximMain.cpp" ] || stale="$stale noxim"
[ "$MAPDIR/new_program" -nt "$MAPDIR/new.cpp" ] || stale="$stale new_program"
[ -x "$MAPDIR/baseline_program" ] || stale="$stale baseline_program"
if [ -n "$stale" ]; then
    echo "ERROR: rebuild on the login node first (older than their sources or missing):$stale"
    echo "       see the header of hpc/run_audit.slurm"
    exit 1
fi

OUT=results_audit/${NAME}_e${EPOCH}
mkdir -p "$BIN/results_audit"
echo "################ PHASE 1 audit: $NAME, $SEEDS seeds, sim $SIM, epoch $EPOCH ($(date '+%F %T'))"

# 1. the static plan, logging the temperature of every thermal round (V8)
echo "==> static mapping with the temperature log (runs HotSpot; ~20 min on graph3)"
( cd "$MAPDIR" && MAPPER_TEMP_LOG="$BIN/results_audit/${NAME}_static_temps.txt" \
    ./new_program "$GRAPH" > /dev/null 2>&1 ) || { echo "static mapper failed"; exit 1; }
cp "$MAPDIR/mapping/test_traffic.txt" "$BIN/traffic_baseline.txt"
cp "$MAPDIR/mapping/task_ledger.json" "$BIN/task_ledger_baseline.json"

# 2. the comparison, keeping every file of every run
OUT_DIR=$OUT REUSE_BASELINE=1 KEEP_FULL=$SEEDS VARIANTS_FILE=$BIN/variants_final.txt \
    "$BIN/compare_variants.sh" "$SIM" "$EPOCH" "$GRAPH" "$SEEDS"

# 3. the audit
echo
cd "$BIN"
set +e
python3 audit_values.py "$OUT" --temp-log "results_audit/${NAME}_static_temps.txt" \
    --report "results_audit/${NAME}_e${EPOCH}_audit.txt"
rc=$?
echo
echo "report: $BIN/results_audit/${NAME}_e${EPOCH}_audit.txt"
[ $rc -eq 0 ] && echo "PHASE 1: every check passed" || echo "PHASE 1: some checks FAILED - see above"
exit $rc
