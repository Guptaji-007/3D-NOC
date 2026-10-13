#!/bin/bash
# Sourced by the hpc/*.slurm scripts: make `python3` a Python >= 3.8.
#
# The analysis scripts (and the epoch traffic generator Noxim calls between
# epochs) need Python 3.8+. The cluster's default python3 is older: with it,
# every generator call fails, Noxim silently keeps the static table, and a
# "dynamic" run is really a static one (0 reloads, 0 tables). So this checks
# the version and loads the anaconda module when the default is too old.
#
# Override the module with PYTHON_MODULE=<name> if anaconda3/2022.10 is not
# the right one (list them with: module avail 2>&1 | grep -iE "python|conda").

py_ok() {
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null
}

if ! py_ok; then
    # `module` is a shell function that batch shells do not always inherit
    if ! type module >/dev/null 2>&1; then
        for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh \
                    /usr/share/Modules/init/bash /usr/share/lmod/lmod/init/bash; do
            [ -f "$init" ] && . "$init" && break
        done
    fi
    type module >/dev/null 2>&1 && module load "${PYTHON_MODULE:-anaconda3/2022.10}" 2>/dev/null
fi

if ! py_ok; then
    echo "ERROR: Python >= 3.8 is required; python3 is $(command -v python3) ($(python3 --version 2>&1))."
    echo "       Find a newer one with:  module avail 2>&1 | grep -iE 'python|conda'"
    echo "       then re-run with:       PYTHON_MODULE=<that module> sbatch $0"
    exit 1
fi
echo "python   : $(command -v python3) ($(python3 --version 2>&1))"
