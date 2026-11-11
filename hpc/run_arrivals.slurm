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
# no mapper can plan for applications that have not arrived yet. PAIR rows
# only: static (file order and longest-first), previous dynamic, heat_lpt
# (gate_lpt without the gate), gate_lpt, and both with fill (MAPPER_FILL: an
# application that fits nowhere in its sqrt(n)-wide strip is placed in a
# wider strip, or across layer pairs, instead of waiting an epoch). All read the same arrival times
# (MAPPER_ARRIVALS). Onruntime and Hybrid DPSO are compared only without
# arrivals (hpc/run_paper_table.slurm): they are the published algorithms,
# unmodified, and do not model arrivals.
#
# On the login node first:
#     export CPATH="$HOME/.local/include" LIBRARY_PATH="$HOME/.local/lib"
#     (cd HotSpot-7.0/standard/pair_algorithm && ../pair_algorithm/verify/build_mapper.sh new.cpp new_program)
# then:  sbatch hpc/run_arrivals.slurm [graph.xml] [load]     (default graph3, load 0.8)
#
# The arrivals file is made here (applications/make_arrivals.py, seed 1):
# Poisson arrivals whose mean gap keeps `load` of the chip's cores busy.
# Results: PAT-Noxim/PAT_Noxim/bin/results_arrivals_l<load>/<graph>_e<epoch>*.txt
# (RESULTS=<dir> sbatch ... writes them to <dir> instead; STATIC_ORDER=file starts every
# dynamic row from the file-order plan instead of the longest-first one)
# Temperature / reliability rows (gate vs Arrhenius cost, measured per epoch):
#   NOXIM_ARGS="-clean 0 -epoch_temp" VARIANTS=variants_thermal.txt \
#   RESULTS=results_arrivals_thermal sbatch hpc/run_arrivals.slurm
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
ROOT=$PWD
p=HotSpot-7.0/standard/pair_algorithm
[ -x "$p/new_program" ] && [ "$p/new_program" -nt "$p/new.cpp" ] || {
    echo "ERROR: build $p/new_program first (see the header)"; exit 1; }
. hpc/python_env.sh
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
LOAD=${2:-0.8}
case "$GRAPH" in /*) ;; *) GRAPH=$ROOT/$GRAPH ;; esac
ARR=$ROOT/HotSpot-7.0/standard/applications/$(basename "$GRAPH" .xml)_arrivals_l$LOAD.txt
# arrivals are paced to the chip actually simulated (DIMS, default 16,8,4)
IFS=, read -r DX DY DZ <<< "${DIMS:-16,8,4}"
CORES=$(( DX * DY * DZ ))
ARR=${ARR%.txt}_c$CORES.txt
python3 HotSpot-7.0/standard/applications/make_arrivals.py "$GRAPH" "$ARR" --load "$LOAD" --cores "$CORES" || exit 1
ARRIVALS=$ARR STATIC_ORDER=${STATIC_ORDER:-lpt} EXTRA_STATIC= \
VARIANTS=${VARIANTS:-variants_arrivals.txt} RESULTS=${RESULTS:-results_arrivals_l$LOAD} REUSE_FIRST=1 AUTO_SIM_PERCENT=100 \
    exec bash hpc/run_final.slurm "$GRAPH" 10 auto "50 100"
