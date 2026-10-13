#!/bin/bash
# Build one mapper source into a binary, exactly as new.sh does, but without
# running it. Run from pair_algorithm/:
#
#     verify/build_mapper.sh new.cpp new_program
#     verify/build_mapper.sh new_baseline.cpp baseline_program
#
# The repository commits HotSpot-7.0/libhotspot.a as an x86 build, which an
# aarch64 machine (e.g. the lima VM on Apple Silicon) cannot link. If linking
# against it fails, a native copy of the library is built once in
# verify/.hotspot_native/ and used instead; the tracked file is not touched.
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
# An empty entry in CPATH (e.g. from `export CPATH=dir:$CPATH` with CPATH
# unset) means "the current directory" to gcc, so the old mapper binary
# ./new would be read as the C++ header <new>. Drop empty and "." entries.
clean_path() { printf '%s' "$1" | tr ':' '\n' | grep -v -e '^$' -e '^\.$' | paste -sd: -; }
for v in CPATH CPLUS_INCLUDE_PATH C_INCLUDE_PATH LIBRARY_PATH; do
    if [ -n "${!v+set}" ]; then
        cleaned=$(clean_path "${!v}")
        if [ -n "$cleaned" ]; then export "$v=$cleaned"; else unset "$v"; fi
    fi
done

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
g++ -c -g "$SRC" -o "$TMP/mapper.o" -I .. ${MAPPER_CXXFLAGS:-}
gcc -c -g ../thermal_simulator.c -o "$TMP/thermal_simulator.o" -I ../../ ${MAPPER_CFLAGS:-}

link() {   # link <library dir>
    g++ -g "$TMP/mapper.o" "$TMP/thermal_simulator.o" -o "$OUT" \
        -L "$1" ${MAPPER_LDFLAGS:-} -lhotspot -ltinyxml2 -lm
}

NATIVE=verify/.hotspot_native
if [ -f "$NATIVE/libhotspot.a" ]; then
    link "$NATIVE"
elif ! link ../../ 2> "$TMP/link.log"; then
    echo "  linking against HotSpot-7.0/libhotspot.a failed (likely not built for"
    echo "  $(uname -m)); building a native copy in $NATIVE/ (one time) ..."
    rm -rf "$NATIVE" && mkdir -p "$NATIVE"
    cp ../../*.c ../../*.h ../../Makefile "$NATIVE/"
    if ! ( cd "$NATIVE" && make lib > build.log 2>&1 ); then
        echo "  HotSpot library build failed; see $NATIVE/build.log" >&2
        cat "$TMP/link.log" >&2
        exit 1
    fi
    if ! link "$NATIVE"; then
        echo "  original link error:" >&2
        cat "$TMP/link.log" >&2
        exit 1
    fi
fi
