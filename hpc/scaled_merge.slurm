#!/bin/bash
#SBATCH --job-name=scaled_merge
#SBATCH --output=hpc/scaled_merge_%j.out
#SBATCH --error=hpc/scaled_merge_%j.err
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=01:00:00
#SBATCH --partition=normal
#
# Step 3 of hpc/submit_scaled.sh: every run is in place - check nothing is
# missing, then make the tables and run the audit. Not meant to be submitted
# by hand (but can be re-run safely: it only reads the runs).
set -uo pipefail
cd "${SLURM_SUBMIT_DIR}"
ROOT=$PWD
. hpc/python_env.sh

BIN=$ROOT/PAT-Noxim/PAT_Noxim/bin
NAME=$(basename "$P_GRAPH" .xml)
names=$(awk 'NF {print $1}' "$BIN/$P_VARIANTS")
cd "$BIN"
status=0
for E in ${P_EPOCHS//:/ }; do
    TAG=results_scaled/${NAME}_e${E}
    echo "################ $NAME, epoch $E"
    # every (version, seed) must have produced a log; a failed task leaves a gap
    missing=""
    for v in static $names; do
        for i in $(seq 1 "$P_SEEDS"); do
            s=$(( P_SEED_BASE + i ))
            [ -f "$TAG/$v/seed_$s.log" ] || missing="$missing $v/seed_$s"
        done
    done
    if [ -n "$missing" ]; then
        echo "MISSING runs (see hpc/scaled_run_*.err):$missing"
        status=1
    fi
    python3 compare_variants.py "$TAG" > "$TAG.txt"
    python3 compare_variants.py "$TAG" --compact | tee "${TAG}_compact.txt"
    python3 audit_values.py "$TAG" --report "${TAG}_audit.txt" | tail -1 || status=1
done
echo
ls -1 results_scaled/*.txt
exit $status
