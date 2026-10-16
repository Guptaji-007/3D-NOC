#!/bin/bash
# Sourced by the hpc/*.slurm scripts, from the 3D_NoC directory:
#   1. make `python3` a Python >= 3.8
#   2. make sure noxim can still start afterwards
#
# 1. The analysis scripts (and the epoch traffic generator Noxim calls between
#    epochs) need Python 3.8+. The cluster's default python3 is older: with it,
#    every generator call fails, Noxim silently keeps the static table, and a
#    "dynamic" run is really a static one (0 reloads, 0 tables). So this checks
#    the version and loads the anaconda module when the default is too old.
#    Override the module with PYTHON_MODULE=<name>.
#
# 2. Loading anaconda also puts anaconda/lib first on LD_LIBRARY_PATH. Its
#    libstdc++ is older than the one noxim and libsystemc were built against
#    (GLIBCXX_3.4.30), so noxim fails to start at all. Python itself does not
#    need that entry (it finds its libraries on its own), so it is removed, and
#    noxim is test-loaded before anything runs.

py_ok() {
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null
}

loaded=0
if ! py_ok; then
    # `module` is a shell function that batch shells do not always inherit
    if ! type module >/dev/null 2>&1; then
        for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh \
                    /usr/share/Modules/init/bash /usr/share/lmod/lmod/init/bash; do
            [ -f "$init" ] && . "$init" && break
        done
    fi
    type module >/dev/null 2>&1 && module load "${PYTHON_MODULE:-anaconda3/2022.10}" 2>/dev/null && loaded=1
fi

if ! py_ok; then
    echo "ERROR: Python >= 3.8 is required; python3 is $(command -v python3) ($(python3 --version 2>&1))."
    echo "       Find a newer one with:  module avail 2>&1 | grep -iE 'python|conda'"
    echo "       then re-run with:       PYTHON_MODULE=<that module> sbatch $0"
    exit 1
fi
echo "python   : $(command -v python3) ($(python3 --version 2>&1))"

# --- 2. keep the Python installation's libraries away from noxim -----------
if [ "$loaded" = 1 ]; then
    py_prefix=$(python3 -c 'import sys; print(sys.prefix)')
    LD_LIBRARY_PATH=$(printf '%s' "${LD_LIBRARY_PATH:-}" | tr ':' '\n' \
        | grep -v -e '^$' -e "^$py_prefix" | paste -sd: -)
    if [ -n "$LD_LIBRARY_PATH" ]; then export LD_LIBRARY_PATH; else unset LD_LIBRARY_PATH; fi
fi

noxim_missing() {   # prints the libraries/versions noxim cannot find (none = OK)
    LD_LIBRARY_PATH="$PWD/systemc-3.0.1/lib-linux64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
        ldd PAT-Noxim/PAT_Noxim/bin/noxim 2>&1 | grep "not found"
}

if [ -x PAT-Noxim/PAT_Noxim/bin/noxim ] && [ -n "$(noxim_missing)" ]; then
    # fall back to the C++ runtime of the compiler that built noxim
    if command -v g++ >/dev/null 2>&1; then
        gxx_lib=$(dirname "$(g++ -print-file-name=libstdc++.so.6)")
        [ -d "$gxx_lib" ] && export LD_LIBRARY_PATH="$gxx_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
fi
if [ -x PAT-Noxim/PAT_Noxim/bin/noxim ] && [ -n "$(noxim_missing)" ]; then
    echo "ERROR: noxim cannot start on $(hostname):"
    noxim_missing | sed 's/^/       /'
    echo "       On the login node, copy the C++ runtime noxim was built with to"
    echo "       ~/.local/lib (already on LD_LIBRARY_PATH in the slurm scripts):"
    echo "           cp \"\$(g++ -print-file-name=libstdc++.so.6)\"* ~/.local/lib/"
    exit 1
fi
[ -x PAT-Noxim/PAT_Noxim/bin/noxim ] && echo "noxim    : libraries OK on $(hostname)"
true
