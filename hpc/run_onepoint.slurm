#!/bin/bash
#SBATCH --job-name=noc_onepoint
#SBATCH --output=hpc/onepoint_%j.out
#SBATCH --error=hpc/onepoint_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=12:00:00
#SBATCH --partition=normal
#
# Professor's request of 11 November: every algorithm, unmodified, on one
# traffic file with ONE seed (1001) and ONE epoch length, with TSV utilisation
# reported for all of them next to every column of the earlier tables.
#   epoch 50 cycles: on the papers' setup it gave our version the better
#                    running time on every file (10-seed results, 50 vs 100)
#   setup            the papers' standard: 8x8x4, ZXY routing, 4-flit buffers
#   rows             PAIR (published, file order), Onruntime, Hybrid DPSO,
#                    previous dynamic, gate_lpt, gate_rel_lpt (ours),
#                    gate_rel_lim90 (variants_paper.txt)
#
# Before submitting: the checkout's four mappers must be built for 8x8x4
# (hpc/build_shape.sh 8 8 4), and for a new workload
#     bash hpc/check_mix.sh <graph.xml>
# must show "ok" for every mapper.
#
#     sbatch hpc/run_onepoint.slurm HotSpot-7.0/standard/applications/graph3.xml
#     sbatch hpc/run_onepoint.slurm HotSpot-7.0/standard/applications/standard_mix.xml
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_onepoint/<graph>_e50_absolute.txt
# (each algorithm's own values), _compact.txt (differences), .txt (full grid),
# _audit.txt. AUTO_SIM_PERCENT=200 gives every run three times PAIR's planned
# schedule to finish in, so a single seed is not cut off by the time limit.
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
STD=HotSpot-7.0/standard
for a in pair_algorithm onruntime_algorithm hybrid_dpso_algorithm; do
    d=$(cat "$STD/$a/new_program.dims" 2>/dev/null || echo 16,8,4)
    [ "$d" = "${DIMS:-8,8,4}" ] || { echo "ERROR: $STD/$a is built for $d, not ${DIMS:-8,8,4} (hpc/build_shape.sh)"; exit 1; }
done
GRAPH=${1:-$STD/applications/graph3.xml}
DIMS=${DIMS:-8,8,4} STATIC_ORDER=file \
EXTRA_STATIC="onruntime:onruntime_algorithm hybrid_dpso:hybrid_dpso_algorithm" \
NOXIM_ARGS=${NOXIM_ARGS:--clean 0 -epoch_temp -routing zxy -buffer 4} \
VARIANTS=${VARIANTS:-variants_paper.txt} RESULTS=${RESULTS:-results_onepoint} \
REUSE_FIRST=1 AUTO_SIM_PERCENT=${AUTO_SIM_PERCENT:-200} \
    exec bash hpc/run_final.slurm "$GRAPH" 1 auto "${EPOCHS:-50}"
