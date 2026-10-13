#!/bin/bash
# One-time build step for the 3D_NoC project on the Bhavani cluster.
#
# Run this directly on the login node (master), NOT via salloc/srun: on this
# cluster the compute nodes turned out to be missing glibc/libstdc++ dev
# headers (stdio.h, features.h), so anything compiled there fails. Only
# "master" has the full toolchain. These are small, few-second compiles, so
# running them on the login node is fine.
#
#   bash hpc/build.sh
set -e

cd "$(dirname "$0")/.."
ROOT="$PWD"
PREFIX="$HOME/.local"

echo "[1/6] Checking compilers..."
g++ --version | head -1
gcc --version | head -1

echo "[2/6] Checking systemc-3.0.1 prebuilt lib..."
if [ ! -f "$ROOT/systemc-3.0.1/lib-linux64/libsystemc.a" ]; then
    echo "libsystemc.a missing, rebuilding systemc-3.0.1 (this takes a while)..."
    cd "$ROOT/systemc-3.0.1"
    ./configure --prefix="$ROOT/systemc-3.0.1" CXXFLAGS="-std=c++17 -O3"
    make -j"$(nproc)"
    make install
    cd "$ROOT"
else
    echo "found $ROOT/systemc-3.0.1/lib-linux64/libsystemc.a, skipping rebuild"
fi

echo "[3/6] Building PAT-Noxim (noxim binary)..."
cd "$ROOT/PAT-Noxim/PAT_Noxim/bin"
make clean >/dev/null 2>&1 || true
make -j"$(nproc)"
test -x ./noxim && echo "noxim built OK"
cd "$ROOT"

echo "[4/6] Building HotSpot-7.0 (hotspot, hotfloorplan, libhotspot.a)..."
cd "$ROOT/HotSpot-7.0"
make clean >/dev/null 2>&1 || true
make -j"$(nproc)"
cd "$ROOT"

echo "[5/6] Checking tinyxml2 (needed by the per-algorithm new.sh scripts)..."
if echo 'int main(){return 0;}' | g++ -x c++ - -ltinyxml2 -o /tmp/tx2check 2>/dev/null; then
    echo "system tinyxml2 already linkable, nothing to do"
    rm -f /tmp/tx2check
else
    echo "tinyxml2 not found system-wide, building the vendored copy in third_party/tinyxml2"
    mkdir -p "$PREFIX/include" "$PREFIX/lib"
    cd "$ROOT/third_party/tinyxml2"
    g++ -O3 -std=c++17 -c tinyxml2.cpp -o tinyxml2.o
    ar rcs libtinyxml2.a tinyxml2.o
    cp tinyxml2.h "$PREFIX/include/"
    cp libtinyxml2.a "$PREFIX/lib/"
    cd "$ROOT"
fi
export CPATH="$PREFIX/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$PREFIX/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"

echo "[6/6] Precompiling new_program for each mapping algorithm..."
# surya_run.sh/new.sh recompile new_program on every single call; the compute
# nodes can't do that (missing headers), so build it once here on the login
# node. new.sh now skips recompiling when new_program is already up to date,
# so the batch job will just execute the binary built here.
GRAPH="$ROOT/HotSpot-7.0/standard/applications/graph3.xml"
for alg in hybrid_dpso_algorithm onruntime_algorithm pair_algorithm shreya_algorithm; do
    echo "  -- $alg --"
    ( cd "$ROOT/HotSpot-7.0/standard/$alg" && ./new.sh "$GRAPH" >/dev/null )
    test -x "$ROOT/HotSpot-7.0/standard/$alg/new_program" && echo "     new_program built OK"
done

echo
echo "Build finished. All binaries (noxim, hotspot, hotfloorplan, new_program x4)"
echo "are precompiled, so the sbatch job only executes them, it never compiles."
if [ -f "$PREFIX/lib/libtinyxml2.a" ]; then
    echo
    echo "tinyxml2 was vendored; these are already exported in hpc/run.slurm:"
    echo "  export CPATH=\"$PREFIX/include\${CPATH:+:\$CPATH}\""
    echo "  export LIBRARY_PATH=\"$PREFIX/lib\${LIBRARY_PATH:+:\$LIBRARY_PATH}\""
fi
