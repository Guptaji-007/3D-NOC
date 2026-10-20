#!/bin/bash
#SBATCH --job-name=noc_scaled
#SBATCH --output=hpc/scaled_%j.out
#SBATCH --error=hpc/scaled_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# PHASE 4: graph3 stretched 100x in time (graph3_x100.xml: every task weight
# x100, same applications, communication and network load), long enough for
# Noxim's thermal model, which reports temperatures every 10,000 cycles.
# static vs dynamic vs gate vs congest (variants_scaled.txt), every run
# audited, with temperature columns.
#
# Make the workload once (from HotSpot-7.0/standard/applications/):
#     python3 make_scaled_workload.py graph3.xml graph3_x100.xml --scale 100
# Timing test first (1 seed, one epoch length):
#     sbatch hpc/run_scaled.slurm HotSpot-7.0/standard/applications/graph3_x100.xml 1 100000 5000
# then the full run (defaults: 5 seeds, sim 100,000, epochs 5,000 and 10,000 -
# graph3's 50 and 100 scaled by the same factor):
#     sbatch hpc/run_scaled.slurm
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_scaled/graph3_x100_e<epoch>_compact.txt
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3_x100.xml}
[ -f "$GRAPH" ] || { echo "no $GRAPH - make it first (see header)"; exit 1; }
VARIANTS=variants_scaled.txt RESULTS=results_scaled REUSE_FIRST=0 \
    exec bash hpc/run_final.slurm "$GRAPH" "${2:-5}" "${3:-100000}" "${4:-5000 10000}"
