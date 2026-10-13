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

set -e
cd "$SLURM_SUBMIT_DIR"

# only needed if hpc/build.sh had to vendor tinyxml2
export CPATH="$HOME/.local/include:$CPATH"
export LIBRARY_PATH="$HOME/.local/lib:$LIBRARY_PATH"
export LD_LIBRARY_PATH="$HOME/.local/lib:$LD_LIBRARY_PATH"

command -v python3 >/dev/null 2>&1 || module load anaconda3/2022.10

# ./compare_runs.sh [sim_cycles] [epoch_cycles] [graph.xml] [reps]
# defaults: sim=auto epoch=auto graph=applications/graph.xml reps=5
./PAT-Noxim/PAT_Noxim/bin/compare_runs.sh "$@"
