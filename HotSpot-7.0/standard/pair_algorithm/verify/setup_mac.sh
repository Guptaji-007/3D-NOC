#!/bin/bash
# One-time setup to run the mapper and the step verifications on macOS
# (Apple Silicon or Intel). Noxim itself still needs the Linux VM.
#
#     HotSpot-7.0/standard/pair_algorithm/verify/setup_mac.sh
#
# Builds a mirror of the run layout in 3D_NoC/.mac_run/ (git-ignored):
#   - a native HotSpot library (the committed libhotspot.a is x86 Linux)
#   - a stand-in for <bits/stdc++.h>, which is GCC-only
#   - copies of the HotSpot NOC configs the mapper writes into
#   - links to new.cpp, new_baseline.cpp, verify/, the graphs and PAT_Noxim,
#     so edits in the repo are picked up immediately
# Running inside the mirror keeps the mapper's outputs (mapping/, ../NOC/*)
# out of the repository. Afterwards:
#
#     cd 3D_NoC/.mac_run/HotSpot-7.0/standard/pair_algorithm
#     source ../../../env.sh
#     verify/run_all_steps.sh ../applications/graph3.xml 100
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../../.." && pwd)            # 3D_NoC
M=$ROOT/.mac_run
HS=$ROOT/HotSpot-7.0
echo "repository : $ROOT"
echo "mirror     : $M"

command -v brew >/dev/null || { echo "Homebrew is required (https://brew.sh)"; exit 1; }
BREW=$(brew --prefix)
[ -f "$BREW/include/tinyxml2.h" ] || brew install tinyxml2

mkdir -p "$M/shim/bits" "$M/HotSpot-7.0/standard/pair_algorithm/mapping" "$M/PAT-Noxim"
cat > "$M/shim/bits/stdc++.h" <<'H'
// macOS stand-in for GCC's <bits/stdc++.h>
#include <algorithm>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iostream>
#include <map>
#include <numeric>
#include <queue>
#include <set>
#include <sstream>
#include <string>
#include <tuple>
#include <unistd.h>
#include <vector>
using namespace std;
H

if [ ! -f "$M/HotSpot-7.0/libhotspot.a" ]; then
    echo "building native HotSpot library ..."
    cp "$HS"/*.c "$HS"/*.h "$HS"/Makefile "$M/HotSpot-7.0/"
    ( cd "$M/HotSpot-7.0" && make lib > build.log 2>&1 ) || {
        echo "HotSpot build failed: $M/HotSpot-7.0/build.log"; exit 1; }
fi

S=$M/HotSpot-7.0/standard
cp "$HS/standard/thermal_simulator.c" "$HS/standard/thermal_simulator.h" "$S/"
if [ ! -d "$S/NOC" ]; then
    echo "copying NOC configs ..."
    cp -R "$HS/standard/NOC" "$S/NOC"
fi
ln -sfn "$HS/standard/applications" "$S/applications"
for f in new.cpp new_baseline.cpp verify; do
    ln -sfn "$HS/standard/pair_algorithm/$f" "$S/pair_algorithm/$f"
done
ln -sfn "$ROOT/PAT-Noxim/PAT_Noxim" "$M/PAT-Noxim/PAT_Noxim"

cat > "$M/env.sh" <<ENV
# source this before verify/*.sh inside the mirror
export MAPPER_CXXFLAGS="-std=c++17 -w -I $M/shim -I $BREW/include"
export MAPPER_CFLAGS="-w"
export MAPPER_LDFLAGS="-L $BREW/lib"
ENV

echo "building mappers ..."
cd "$S/pair_algorithm"
source "$M/env.sh"
verify/build_mapper.sh new_baseline.cpp baseline_program 2>&1 | grep -v "reducing alignment" || true
verify/build_mapper.sh new.cpp new_program 2>&1 | grep -v "reducing alignment" || true
[ -x new_program ] && [ -x baseline_program ] || { echo "mapper build failed"; exit 1; }
echo
echo "ready. Next:"
echo "    cd $S/pair_algorithm && source ../../../env.sh"
echo "    verify/run_all_steps.sh ../applications/graph.xml 100"
