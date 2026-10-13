#!/bin/bash
#SBATCH --job-name=3dnoc
#SBATCH --output=hpc/noc_%j.out
#SBATCH --error=hpc/noc_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=04:00:00
#SBATCH --partition=normal

set -e
cd "$SLURM_SUBMIT_DIR"

# only needed if hpc/build.sh had to vendor tinyxml2 (new.sh recompiles each run)
export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

. hpc/python_env.sh

./total_results.sh
