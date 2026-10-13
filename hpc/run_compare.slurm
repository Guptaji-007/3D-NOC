#!/bin/bash
#SBATCH --job-name=noc_compare
#SBATCH --output=hpc/compare_%j.out
#SBATCH --error=hpc/compare_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=02:00:00
#SBATCH --partition=normal
#
# Static vs dynamic (compare_runs.sh). Submit from the 3D_NoC directory:
#     sbatch hpc/run_compare.slurm [sim] [epoch] [graph.xml] [reps]

set -e
# sbatch: the directory sbatch was run from; plain `bash`: this script's parent
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
[ -d PAT-Noxim ] || { echo "run from the 3D_NoC directory: sbatch hpc/run_compare.slurm"; exit 1; }

# only needed if hpc/build.sh had to vendor tinyxml2
export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

. hpc/python_env.sh

# ./compare_runs.sh [sim_cycles] [epoch_cycles] [graph.xml] [reps]
# defaults: sim=auto epoch=auto graph=applications/graph.xml reps=5
./PAT-Noxim/PAT_Noxim/bin/compare_runs.sh "$@"
