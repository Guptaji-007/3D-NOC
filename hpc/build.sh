#!/bin/bash
# One-time build step for the 3D_NoC project on the Bhavani cluster.
# Run from an interactive allocation (salloc), not the bare login node:
#   salloc -N 1 -n 1 -t 00:30:00
#   bash hpc/build.sh
set -e

cd "$(dirname "$0")/.."
ROOT="$PWD"
PREFIX="$HOME/.local"

echo "[1/5] Checking compilers..."
g++ --version | head -1
gcc --version | head -1

echo "[2/5] Checking systemc-3.0.1 prebuilt lib..."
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

echo "[3/5] Building PAT-Noxim (noxim binary)..."
cd "$ROOT/PAT-Noxim/PAT_Noxim/bin"
make clean >/dev/null 2>&1 || true
make -j"$(nproc)"
test -x ./noxim && echo "noxim built OK"
cd "$ROOT"

echo "[4/5] Building HotSpot-7.0 (hotspot, hotfloorplan, libhotspot.a)..."
cd "$ROOT/HotSpot-7.0"
make clean >/dev/null 2>&1 || true
make -j"$(nproc)"
cd "$ROOT"

echo "[5/5] Checking tinyxml2 (needed by the per-algorithm new.sh scripts)..."
if echo 'int main(){return 0;}' | g++ -x c++ - -ltinyxml2 -o /tmp/tx2check 2>/dev/null; then
    echo "system tinyxml2 already linkable, nothing to do"
    rm -f /tmp/tx2check
else
    echo "tinyxml2 not found system-wide, vendoring a static build into $PREFIX"
    mkdir -p "$ROOT/third_party" "$PREFIX/include" "$PREFIX/lib"
    if [ ! -d "$ROOT/third_party/tinyxml2" ]; then
        git clone --depth 1 https://github.com/leethomason/tinyxml2.git "$ROOT/third_party/tinyxml2"
    fi
    cd "$ROOT/third_party/tinyxml2"
    g++ -O3 -std=c++17 -c tinyxml2.cpp -o tinyxml2.o
    ar rcs libtinyxml2.a tinyxml2.o
    cp tinyxml2.h "$PREFIX/include/"
    cp libtinyxml2.a "$PREFIX/lib/"
    cd "$ROOT"
    echo "Add this to your shell profile (and to any sbatch script before running):"
    echo "  export CPATH=\"$PREFIX/include:\$CPATH\""
    echo "  export LIBRARY_PATH=\"$PREFIX/lib:\$LIBRARY_PATH\""
fi

echo
echo "Build finished. If tinyxml2 was vendored above, export CPATH/LIBRARY_PATH"
echo "in your shell (and in hpc/run.slurm) before running the simulations."
