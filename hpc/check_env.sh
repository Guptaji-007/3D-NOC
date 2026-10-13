#!/bin/bash
# Run this on the Bhavani login node (from inside the 3D_NoC directory) to see
# what's already available before building. It makes no changes.

echo "== host =="
hostname
uname -m

echo
echo "== compilers =="
which gcc g++ make 2>/dev/null
gcc --version 2>/dev/null | head -1
g++ --version 2>/dev/null | head -1

echo
echo "== module system =="
if command -v module >/dev/null 2>&1; then
    module avail 2>&1 | grep -iE "gcc|gnu" | head -20
    echo "--- conda/anaconda modules ---"
    module avail 2>&1 | grep -iE "conda|anaconda" | head -10
else
    echo "no 'module' command found"
fi

echo
echo "== tinyxml2 =="
pkg-config --exists tinyxml2 && pkg-config --cflags --libs tinyxml2 || echo "no system pkg-config entry for tinyxml2"
find /usr/include /usr/local/include "$HOME/.local/include" -iname "tinyxml2.h" 2>/dev/null

echo
echo "== conda availability (fallback for tinyxml2) =="
command -v conda >/dev/null 2>&1 && conda --version || echo "no conda on PATH"

echo
echo "== systemc-3.0.1 prebuilt lib (already committed to the repo) =="
ls -la systemc-3.0.1/lib-linux64/libsystemc.a 2>/dev/null || echo "MISSING: systemc-3.0.1/lib-linux64/libsystemc.a"
file systemc-3.0.1/lib-linux64/libsystemc.a 2>/dev/null

echo
echo "== tgff binary =="
file tgff-3.5/tgff 2>/dev/null || echo "tgff binary not present, will build from source"

echo
echo "== slurm =="
which sbatch squeue salloc 2>/dev/null
sinfo 2>&1 | head -10
