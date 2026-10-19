#!/bin/bash
# PHASE 4 in parallel: one simulation per Slurm job, so a long workload
# (graph3_x100: one 100,000-cycle run takes ~11 min) finishes in about an hour
# instead of eight.
#
# Run on the LOGIN node, from the 3D_NoC directory (it only submits jobs):
#
#     bash hpc/submit_scaled.sh                      # defaults below
#     bash hpc/submit_scaled.sh <graph.xml> <seeds> <sim> "<epochs>" <variants file>
#
# It submits three steps, each starting when the previous one succeeded:
#   1. prep   static mapping once (HotSpot, ~20 min) -> the shared static table
#   2. runs   a job array, one task per (epoch length, seed, version); each
#             task copies Noxim and the mappers into its own folder, so tasks
#             never share working files
#   3. merge  collects every task's results into one folder per epoch length,
#             then makes the tables and runs the audit, as for every other phase
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_scaled/<graph>_e<epoch>_compact.txt
set -euo pipefail
cd "$(dirname "$0")/.."
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3_x100.xml}
SEEDS=${2:-5}
SIM=${3:-100000}
EPOCHS=${4:-5000 10000}
VARIANTS=${5:-variants_scaled.txt}
SEED_BASE=${SEED_BASE:-1000}

[ -f "$GRAPH" ] || { echo "no $GRAPH"; exit 1; }
BIN=PAT-Noxim/PAT_Noxim/bin
[ -f "$BIN/$VARIANTS" ] || { echo "no $BIN/$VARIANTS"; exit 1; }
NV=$(awk 'NF' "$BIN/$VARIANTS" | wc -l)
NE=$(echo $EPOCHS | wc -w)
TASKS=$(( NE * SEEDS * (NV + 1) ))     # +1: the static run of each seed

# epochs travel as "5000:10000": sbatch --export splits its list on commas
EXPORT="ALL,P_GRAPH=$GRAPH,P_SEEDS=$SEEDS,P_SIM=$SIM,P_EPOCHS=$(echo $EPOCHS | tr ' ' ':'),P_VARIANTS=$VARIANTS,P_SEED_BASE=$SEED_BASE"
PREP=$(sbatch --parsable --export="$EXPORT" hpc/scaled_prep.slurm)
RUNS=$(sbatch --parsable --export="$EXPORT" --dependency=afterok:"$PREP" \
       --array=0-$(( TASKS - 1 )) hpc/scaled_part.slurm)
MERGE=$(sbatch --parsable --export="$EXPORT" --dependency=afterany:"$RUNS" hpc/scaled_merge.slurm)

echo "graph $GRAPH: $SEEDS seeds x epochs [$EPOCHS] x ($NV versions + static) = $TASKS runs"
echo "  prep  job $PREP"
echo "  runs  job $RUNS (array of $TASKS, start after prep)"
echo "  merge job $MERGE (after all runs)"
echo
echo "watch:   squeue -u \$USER"
echo "results: $BIN/results_scaled/<graph>_e<epoch>_compact.txt and _audit.txt"
