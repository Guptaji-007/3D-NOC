#!/bin/bash
#SBATCH --job-name=noc_paper
#SBATCH --output=hpc/paper_%j.out
#SBATCH --error=hpc/paper_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=24:00:00
#SBATCH --partition=normal
#
# The comparison table of the report, with the PAIR paper's baselines and
# Li et al.'s metrics. Rows (all on the same seeds):
#   static_fileorder      the original PAIR static plan
#   static                PAIR static plan, longest application first
#   static_onruntime      Onruntime            (PAIR paper's baseline)
#   static_hybrid_dpso    Hybrid DPSO          (PAIR paper's baseline)
#   dynamic               previous dynamic PAIR
#   gate_lpt              ours, no reliability in the mapping
#   gate_rel_lpt          ours, reliability cost
#   gate_rel_lim90        ours, final: reliability cost + 90 C limit (variants_paper.txt)
# Metrics: running time (makespan), latency, buffer waiting, energy, hot-spot
# power, TSV edges, node layer, waiting time (PAIR-based rows), mapping time,
# epoch peak and mean temperature, MTTF.
# 10 seeds, 50- and 100-cycle epochs, audited.
#
# On the login node first (only after new.cpp files change):
#     export CPATH="$HOME/.local/include" LIBRARY_PATH="$HOME/.local/lib"
#     cd HotSpot-7.0/standard/pair_algorithm && verify/build_mapper.sh new.cpp new_program && cd -
#     for a in onruntime_algorithm hybrid_dpso_algorithm; do
#         (cd HotSpot-7.0/standard/$a && ../pair_algorithm/verify/build_mapper.sh new.cpp new_program)
#     done
# then:  sbatch hpc/run_paper_table.slurm [graph.xml]       (default graph3)
# Several traffic files, one job at a time: sbatch --dependency=singleton ... for each.
#
# Results: PAT-Noxim/PAT_Noxim/bin/results_compare/<graph>_e<epoch>*.txt
# The main view, everything against the original PAIR plan:
#     python3 compare_variants.py results_compare/<graph>_e50 --compact --reference static_fileorder
cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
[ -d PAT-Noxim ] || [ ! -d ../PAT-Noxim ] || cd ..
for a in onruntime_algorithm hybrid_dpso_algorithm; do
    p=HotSpot-7.0/standard/$a
    [ -x "$p/new_program" ] && [ "$p/new_program" -nt "$p/new.cpp" ] || {
        echo "ERROR: build $p/new_program first (see the header)"; exit 1; }
done
GRAPH=${1:-HotSpot-7.0/standard/applications/graph3.xml}
STATIC_ORDER=lpt EXTRA_STATIC="onruntime:onruntime_algorithm hybrid_dpso:hybrid_dpso_algorithm" \
NOXIM_ARGS=${NOXIM_ARGS:--clean 0 -epoch_temp} \
VARIANTS=variants_paper.txt RESULTS=${RESULTS:-results_compare} REUSE_FIRST=1 AUTO_SIM_PERCENT=100 \
    exec bash hpc/run_final.slurm "$GRAPH" 10 auto "50 100"
