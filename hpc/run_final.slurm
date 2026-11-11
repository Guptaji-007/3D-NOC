#!/bin/bash
#SBATCH --job-name=noc_final
#SBATCH --output=hpc/final_%j.out
#SBATCH --error=hpc/final_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# The main result: static vs dynamic vs heat / gate / congest (no spread, no
# fill), 10 seeds, at 50- AND 100-cycle epochs, one after the other in a single
# job (compare_variants.sh reuses working files in PAT_Noxim/bin, so two
# comparisons must never run at the same time).
#
# Build Noxim and the two mappers on the login node first (after every pull):
#     cd PAT-Noxim/PAT_Noxim/bin && make -j4 && cd ../../..
#     cd HotSpot-7.0/standard/pair_algorithm
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#     verify/build_mapper.sh new.cpp new_program
# then, from the 3D_NoC directory:
#     sbatch hpc/run_final.slurm                       # graph3, 10 seeds, epochs 50 and 100
#     sbatch hpc/run_final.slurm <graph.xml> <seeds> <sim> "<epochs>"
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_final/<graph>_e<epoch>/ (raw runs),
#          results_final/<graph>_e<epoch>.txt (the table) and
#          results_final/<graph>_e<epoch>_audit.txt (Phase 1 checks on it).

set -e -o pipefail   # a failed comparison stops the job, even though its output goes through tee
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
[ -d PAT-Noxim ] || { echo "run from the 3D_NoC directory: sbatch hpc/run_final.slurm"; exit 1; }
ROOT=$PWD

# Only one job may use this checkout at a time: every comparison shares the
# working files in PAT_Noxim/bin (epoch_traffic/, traffic_*.txt, ...), and two
# at once corrupt each other's runs. flock in compare_variants.sh does not
# reach across compute nodes, so ask Slurm: if an older job from this
# checkout is running, this one stops (the older one keeps going).
if [ -n "${SLURM_JOB_ID:-}" ] && command -v squeue > /dev/null; then
    others=$(squeue -h -u "$USER" -t RUNNING -o "%i %Z" | awk -v me="$SLURM_JOB_ID" \
        -v a="$ROOT" -v b="$ROOT/hpc" '$1 + 0 < me + 0 && ($2 == a || $2 == b) {print $1}')
    if [ -n "$others" ]; then
        echo "ERROR: job $others is already running from $ROOT; two jobs would overwrite"
        echo "each other's files. Wait for it to finish (squeue -u $USER), then submit once."
        exit 1
    fi
fi

export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

. hpc/python_env.sh

GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
SEEDS=${2:-10}
SIM=${3:-1200}
EPOCHS=${4:-50 100}
case "$GRAPH" in /*) ;; *) GRAPH=$ROOT/$GRAPH ;; esac
NAME=$(basename "$GRAPH" .xml)

BIN=$ROOT/PAT-Noxim/PAT_Noxim/bin
MAPDIR=$ROOT/HotSpot-7.0/standard/pair_algorithm
for m in baseline_program new_program; do
    [ -x "$MAPDIR/$m" ] || { echo "missing $MAPDIR/$m - build it on the login node (see header)"; exit 1; }
done
[ -x "$BIN/noxim" ] || { echo "missing $BIN/noxim - build it on the login node (see header)"; exit 1; }

# VARIANTS / RESULTS / REUSE_FIRST are set by wrappers such as
# hpc/run_sweep.slurm; the defaults are the Phase 2 comparison
VARIANTS=${VARIANTS:-variants_final.txt}
RES=${RESULTS:-results_final}
[ -f "$BIN/$VARIANTS" ] || { echo "no $BIN/$VARIANTS"; exit 1; }
mkdir -p "$BIN/$RES"
# what this job actually runs: a pull that did not happen shows up here
echo "commit: $(git -C "$ROOT" log -1 --format='%h %s' 2>/dev/null || echo unknown)"
echo "rows:   $(grep -v '^#' "$BIN/$VARIANTS" | awk 'NF {printf "%s ", $1}')"
first=1
for EPOCH in $EPOCHS; do
    TAG=${NAME}_e${EPOCH}
    echo
    echo "################ $NAME, epoch $EPOCH, $SEEDS seeds   ($(date '+%F %T'))"
    # the first comparison makes the static table; later ones reuse it
    REUSE=$([ $first = 1 ] && echo "${REUSE_FIRST:-0}" || echo 1)
    OUT_DIR=$RES/$TAG REUSE_BASELINE=$REUSE KEEP_FULL=1 \
        VARIANTS_FILE=$BIN/$VARIANTS \
        "$BIN/compare_variants.sh" "$SIM" "$EPOCH" "$GRAPH" "$SEEDS" \
        | tee "$BIN/$RES/$TAG.log"
    # the tables alone, for the report: full grid, and one row per version
    ( cd "$BIN" && python3 compare_variants.py "$RES/$TAG" ) > "$BIN/$RES/$TAG.txt"
    ( cd "$BIN" && python3 compare_variants.py "$RES/$TAG" --compact ) > "$BIN/$RES/${TAG}_compact.txt"
    ( cd "$BIN" && python3 compare_variants.py "$RES/$TAG" --absolute ) > "$BIN/$RES/${TAG}_absolute.txt"
    # Phase 1 checks on these very results (seed 1 kept every file)
    ( cd "$BIN" && python3 audit_values.py "$RES/$TAG" --dims "${DIMS:-16,8,4}" \
        --report "$RES/${TAG}_audit.txt" ) || echo "AUDIT FAILED for $TAG - see above"
    first=0
done

echo
echo "done ($(date '+%F %T')). Tables:"
ls -1 "$BIN/$RES"/*.txt
