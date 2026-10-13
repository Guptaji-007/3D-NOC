#!/bin/bash
#SBATCH --job-name=noc_variants
#SBATCH --output=hpc/variants_%j.out
#SBATCH --error=hpc/variants_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# The placement-objective comparison (compare_variants.sh): static vs dynamic
# vs heat / gate / congest. Build the two mappers first, on the login node:
#     cd HotSpot-7.0/standard/pair_algorithm
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#     verify/build_mapper.sh new.cpp new_program
# then submit from the 3D_NoC directory:
#     sbatch hpc/run_variants.slurm [sim] [epoch] [graph.xml] [reps] [variants file]
# e.g.
#     sbatch hpc/run_variants.slurm 1200 50 HotSpot-7.0/standard/applications/graph3.xml 5 variants_nospread.txt

set -e
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
[ -d PAT-Noxim ] || { echo "run from the 3D_NoC directory: sbatch hpc/run_variants.slurm"; exit 1; }
ROOT=$PWD

export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

. hpc/python_env.sh

SIM=${1:-1200}
EPOCH=${2:-50}
GRAPH=${3:-HotSpot-7.0/standard/applications/graph3.xml}
REPS=${4:-5}
case "$GRAPH" in /*) ;; *) GRAPH=$ROOT/$GRAPH ;; esac
if [ -n "${5:-}" ]; then
    case "$5" in /*) export VARIANTS_FILE=$5 ;; *) export VARIANTS_FILE=$ROOT/PAT-Noxim/PAT_Noxim/bin/$5 ;; esac
fi

./PAT-Noxim/PAT_Noxim/bin/compare_variants.sh "$SIM" "$EPOCH" "$GRAPH" "$REPS"
