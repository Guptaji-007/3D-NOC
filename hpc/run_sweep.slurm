#!/bin/bash
#SBATCH --job-name=noc_sweep
#SBATCH --output=hpc/sweep_%j.out
#SBATCH --error=hpc/sweep_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# PHASE 3: weight sensitivity around the gate setting (variants_sweep.txt):
# gate threshold 0.8 / 0.9 / 0.95, beta 0 / 0.5 / 1 / 2, gamma 0 / 0.25 / 0.5 / 1,
# one change at a time. 10 seeds, epochs 50 and 100, each audited.
# Same procedure as hpc/run_final.slurm (Phase 2); never run both at once.
#
#     sbatch hpc/run_sweep.slurm
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_sweep/graph3_e<epoch>_compact.txt
#          (one row per setting), plus the full tables and audits.
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
# the static plan from Phase 2 is reused (checked to belong to the graph)
VARIANTS=variants_sweep.txt RESULTS=results_sweep REUSE_FIRST=1 \
    exec bash hpc/run_final.slurm "$@"
