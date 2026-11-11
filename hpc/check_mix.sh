#!/bin/bash
# Mappers only, no simulation (seconds; fine on the login node): does every
# mapper of THIS checkout produce a full plan for each workload given?
#
#     bash hpc/check_mix.sh HotSpot-7.0/standard/applications/standard_mix.xml [...]
#
# Runs PAIR (file order), Onruntime and Hybrid DPSO exactly as
# compare_variants.sh does (unchanged programs, built for this checkout's chip
# by hpc/build_shape.sh) and prints, per mapper, the traffic its plan carries
# and the highest core it uses. Every mapper must carry the same traffic as
# PAIR (the same workload): a much smaller volume means the mapper left
# applications unplaced (Onruntime produces an empty plan when its region
# search finds no layout). Do not run it while a comparison runs in this
# checkout: the mappers write their plans into their own mapping/ folders.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
export LD_LIBRARY_PATH="$HOME/.local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"   # tinyxml2, as run_final.slurm
STD=$ROOT/HotSpot-7.0/standard
DIMS=$(cat "$STD/pair_algorithm/new_program.dims" 2>/dev/null || echo 16,8,4)
IFS=, read -r DX DY DZ <<< "$DIMS"
NODES=$(( DX * DY * DZ ))
echo "chip ${DX}x${DY}x${DZ} ($NODES cores), mappers built for $DIMS"
for g in "$@"; do
    case "$g" in /*) ;; *) g=$ROOT/$g ;; esac
    echo "=== $(basename "$g")"
    ref=""
    for alg in pair_algorithm onruntime_algorithm hybrid_dpso_algorithm; do
        dims=$(cat "$STD/$alg/new_program.dims" 2>/dev/null || echo 16,8,4)
        [ "$dims" = "$DIMS" ] || { echo "  $alg: built for $dims, not $DIMS (run hpc/build_shape.sh)"; continue; }
        mkdir -p "$STD/$alg/mapping"
        rm -f "$STD/$alg/mapping/test_traffic.txt"
        start=$(date +%s)
        ( cd "$STD/$alg" && timeout 1800 ./new_program "$g" > /dev/null 2>&1 )
        rc=$?
        t=$STD/$alg/mapping/test_traffic.txt
        if [ ! -s "$t" ]; then
            echo "  $alg: NO PLAN (exit $rc, $(( $(date +%s) - start )) s)"
            continue
        fi
        read -r vol rows maxnode end < <(awk 'NF && $1 !~ /^%/ {v += $3 * ($6 - $5); n++;
            if ($1 > m) m = $1; if ($2 > m) m = $2; if ($6 > h) h = $6}
            END {printf "%.1f %d %d %d\n", v, n, m, h}' "$t")
        [ -z "$ref" ] && ref=$vol
        verdict=$(awk -v v="$vol" -v r="$ref" -v m="$maxnode" -v n="$NODES" 'BEGIN {
            if (m >= n) print "BAD: uses cores outside the chip";
            else if (r > 0 && (v / r < 0.99 || v / r > 1.01)) printf "INCOMPLETE: %.1f%% of PAIR'"'"'s traffic\n", 100 * v / r;
            else print "ok"}')
        printf "  %-22s volume %10.1f packets, %5d flows, schedule ends %6d, highest core %4d  -> %s (%d s)\n" \
            "$alg" "$vol" "$rows" "$end" "$maxnode" "$verdict" "$(( $(date +%s) - start ))"
    done
done
