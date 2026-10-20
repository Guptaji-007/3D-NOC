#!/bin/bash
#SBATCH --job-name=noc_multimedia
#SBATCH --output=hpc/multimedia_%j.out
#SBATCH --error=hpc/multimedia_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=06:00:00
#SBATCH --partition=normal
#
# Real multimedia benchmark: a mix of 48 DVOPD / VOPD / MWD applications
# (multimedia_mix.xml, made by HotSpot-7.0/standard/applications/
# make_multimedia_mix.py), static vs dynamic vs 11 objective settings
# (variants_multimedia.txt: heat, gate, congestion, alpha, beta, gamma),
# 10 seeds, 50- and 100-cycle epochs, every run audited.
# Same procedure as hpc/run_final.slurm; never run two of these at once.
#
#     sbatch hpc/run_multimedia.slurm [sim]
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_multimedia/multimedia_mix_e<epoch>_compact.txt
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
GRAPH=HotSpot-7.0/standard/applications/multimedia_mix.xml
[ -f "$GRAPH" ] || { echo "no $GRAPH - see the header of make_multimedia_mix.py"; exit 1; }
# sim: default auto = 2 x the static schedule + 100 cycles (graph3: 1200 for 559)
VARIANTS=variants_multimedia.txt RESULTS=results_multimedia REUSE_FIRST=1 AUTO_SIM_PERCENT=100 \
    exec bash hpc/run_final.slurm "$GRAPH" 10 "${1:-auto}" "50 100"
