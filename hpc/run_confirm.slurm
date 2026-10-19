#!/bin/bash
#SBATCH --job-name=noc_confirm
#SBATCH --output=hpc/confirm_%j.out
#SBATCH --error=hpc/confirm_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# PHASE 3b: confirm the best settings of the sweep on FRESH seeds 1011-1020.
# The sweep chose g95 and c025 as the best of 9 settings measured on seeds
# 1001-1010; the best of many looks better than it is on the seeds it was
# picked on, so it has to hold up on seeds it has never seen. Also tests the
# untried combination g95 + gamma 0.25 (variants_confirm.txt).
# Same procedure as hpc/run_final.slurm; never run two of these at once.
#
#     sbatch hpc/run_confirm.slurm
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_confirm/graph3_e<epoch>_compact.txt
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
VARIANTS=variants_confirm.txt RESULTS=results_confirm REUSE_FIRST=1 SEED_BASE=1010 \
    exec bash hpc/run_final.slurm "$@"
