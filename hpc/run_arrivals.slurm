#!/bin/bash
#SBATCH --job-name=noc_arrivals
#SBATCH --output=hpc/arrivals_%j.out
#SBATCH --error=hpc/arrivals_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=24:00:00
#SBATCH --partition=normal
#
# Step 3: applications ARRIVE over time instead of all waiting at cycle 0, so
# no mapper can plan for applications that have not arrived yet. Same rows as
# hpc/run_paper_table.slurm (PAIR file order and longest-first, Onruntime,
# Hybrid DPSO, previous dynamic, gate, gate_lpt) plus gate_lpt_early (an
# application starts as soon as it has arrived and a region is free).
# Every mapper reads the same arrival times (MAPPER_ARRIVALS).
#
# On the login node first (all three mappers changed):
#     export CPATH="$HOME/.local/include" LIBRARY_PATH="$HOME/.local/lib"
#     for a in pair_algorithm onruntime_algorithm hybrid_dpso_algorithm; do
#         (cd HotSpot-7.0/standard/$a && ../pair_algorithm/verify/build_mapper.sh new.cpp new_program)
#     done
# then:  sbatch hpc/run_arrivals.slurm [graph.xml] [load]     (default graph3, load 0.8)
#
# The arrivals file is made here (applications/make_arrivals.py, seed 1):
# Poisson arrivals whose mean gap keeps `load` of the chip's cores busy.
# Results: PAT-Noxim/PAT_Noxim/bin/results_arrivals_l<load>/<graph>_e<epoch>*.txt
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
ROOT=$PWD
for a in pair_algorithm onruntime_algorithm hybrid_dpso_algorithm; do
    p=HotSpot-7.0/standard/$a
    [ -x "$p/new_program" ] && [ "$p/new_program" -nt "$p/new.cpp" ] || {
        echo "ERROR: build $p/new_program first (see the header)"; exit 1; }
done
. hpc/python_env.sh
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
LOAD=${2:-0.8}
case "$GRAPH" in /*) ;; *) GRAPH=$ROOT/$GRAPH ;; esac
ARR=$ROOT/HotSpot-7.0/standard/applications/$(basename "$GRAPH" .xml)_arrivals_l$LOAD.txt
python3 HotSpot-7.0/standard/applications/make_arrivals.py "$GRAPH" "$ARR" --load "$LOAD" || exit 1
ARRIVALS=$ARR STATIC_ORDER=lpt \
EXTRA_STATIC="onruntime:onruntime_algorithm hybrid_dpso:hybrid_dpso_algorithm" \
VARIANTS=variants_arrivals.txt RESULTS=results_arrivals_l$LOAD REUSE_FIRST=1 AUTO_SIM_PERCENT=100 \
    exec bash hpc/run_final.slurm "$GRAPH" 10 auto "50 100"
