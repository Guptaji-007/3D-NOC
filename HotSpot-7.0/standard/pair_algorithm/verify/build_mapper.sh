#!/bin/bash
# Build one mapper source into a binary, exactly as new.sh does, but without
# running it. Run from pair_algorithm/:
#
#     verify/build_mapper.sh new.cpp new_program
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#
# MAPPER_CXXFLAGS / MAPPER_CFLAGS / MAPPER_LDFLAGS add include and library
# paths for machines laid out differently from the VM.
set -e
SRC=$1
OUT=$2
if [ -z "$SRC" ] || [ -z "$OUT" ]; then
    echo "usage: verify/build_mapper.sh <source.cpp> <output-binary>" >&2
    exit 2
fi
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
g++ -c -g "$SRC" -o "$TMP/mapper.o" -I .. ${MAPPER_CXXFLAGS:-}
gcc -c -g ../thermal_simulator.c -o "$TMP/thermal_simulator.o" -I ../../ ${MAPPER_CFLAGS:-}
g++ -g "$TMP/mapper.o" "$TMP/thermal_simulator.o" -o "$OUT" \
    -L ../../ ${MAPPER_LDFLAGS:-} -lhotspot -ltinyxml2 -lm
