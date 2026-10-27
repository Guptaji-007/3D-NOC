#!/bin/bash
#SBATCH --job-name=noc_makespan
#SBATCH --output=hpc/makespan_%j.out
#SBATCH --error=hpc/makespan_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=08:00:00
#SBATCH --partition=normal
#
# GOAL: finish the workload sooner than the static plan, without making
# messages slower or the chip hotter.
#
# The static plan is made longest-first (STATIC_ORDER=lpt); the original
# file-order plan is simulated as an extra row, static_fileorder, so every
# version is compared with both plans on the same seeds. Versions
# (variants_makespan.txt): the previous algorithm, gate in file order, and gate
# / heat with longest-first ordering. 10 seeds, 50- and 100-cycle epochs,
# audited. Never run two comparisons at once.
#
# Rebuild the mapper first (new.cpp changed: MAPPER_ORDER, MAPPER_EARLY), on
# the login node:
#     cd HotSpot-7.0/standard/pair_algorithm && verify/build_mapper.sh new.cpp new_program
#
#     sbatch hpc/run_makespan.slurm [graph.xml]       # default graph3
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_makespan/<graph>_e<epoch>_compact.txt
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
STATIC_ORDER=lpt VARIANTS=variants_makespan.txt RESULTS=results_makespan REUSE_FIRST=1 AUTO_SIM_PERCENT=100 \
    exec bash hpc/run_final.slurm "$GRAPH" 10 auto "50 100"
