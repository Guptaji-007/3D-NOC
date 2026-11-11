#!/bin/bash
# Build all four mappers of this checkout for one chip size:
#
#     bash hpc/build_shape.sh 8 8 4        (from the 3D_NoC directory, login node)
#
# The mappers fix the chip size at compile time (const int Gw/Gl/Gh = 16/8/4).
# For each one, a temporary copy of its source with only those three numbers
# changed is compiled; the tracked source files are not modified, so the
# algorithms are exactly the published / committed ones. PAIR's paper runs the
# same mappers at 4x4x4, 8x8x4, 8x8x8 and 16x8x4 (HotSpot inputs for those are
# in HotSpot-7.0/standard/NOC/).
#
# The binaries replace the 16x8x4 ones of THIS checkout, so use one checkout
# copy per chip size, and run comparisons there with DIMS=<x>,<y>,<z>
# (compare_variants.sh refuses a mismatch). bash hpc/build_shape.sh 16 8 4
# restores the default.
set -euo pipefail
W=${1:?usage: build_shape.sh <x> <y> <z>}; L=${2:?}; H=${3:?}
ROOT=${ROOT:-$(cd "$(dirname "$0")/.." && pwd)}
STD=$ROOT/HotSpot-7.0/standard
[ -d "$STD/NOC/${W}x${L}x${H}" ] || echo "note: no HotSpot inputs in $STD/NOC/${W}x${L}x${H}; the static thermal step may fail"
export CPATH="$HOME/.local/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$HOME/.local/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"

build() {   # build <algorithm dir> <source> <binary>
    local dir=$STD/$1 src=$2 out=$3 tmp=".shape_$2"
    (
        cd "$dir"
        sed -E -e "s/^const int Gw = [0-9]+;/const int Gw = $W;/" \
               -e "s/^const int Gl = [0-9]+;/const int Gl = $L;/" \
               -e "s/^const int Gh = [0-9]+;/const int Gh = $H;/" "$src" > "$tmp"
        trap 'rm -f "$tmp"' EXIT
        n=$(grep -c -E "^const int (Gw = $W|Gl = $L|Gh = $H);" "$tmp" || true)
        [ "$n" = 3 ] || { echo "ERROR: $1/$src: expected 3 size constants, changed $n"; exit 1; }
        changed=$(diff "$src" "$tmp" | grep -c '^>' || true)
        [ "$changed" -le 3 ] || { echo "ERROR: $1/$src: $changed lines differ, expected at most 3"; exit 1; }
        if [ "$1" = pair_algorithm ]; then
            verify/build_mapper.sh "$tmp" "$out"
        else
            ../pair_algorithm/verify/build_mapper.sh "$tmp" "$out"
        fi
        echo "${W},${L},${H}" > "$out.dims"
        echo "built $1/$out for ${W}x${L}x${H}"
    )
}

build pair_algorithm      new.cpp          new_program
build pair_algorithm      new_baseline.cpp baseline_program
build onruntime_algorithm new.cpp          new_program
build hybrid_dpso_algorithm new.cpp        new_program
