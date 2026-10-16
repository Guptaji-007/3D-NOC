#!/bin/bash
# STEP 0 - the restructured objective must reproduce the original algorithm.
#
# Run from pair_algorithm/:
#     verify/verify_step0_identity.sh                     # graph.xml + graph3.xml
#     verify/verify_step0_identity.sh ../applications/graph.xml
#
# Builds new_baseline.cpp (the frozen previous algorithm) and new.cpp, runs
# both on identical inputs and requires byte-identical output:
#   A. static mode, per graph           - the path compare_runs.sh's static arm uses
#   B. resume mode, per graph           - the path every epoch of the dynamic arm uses
#   C. a deliberately different objective must NOT match - proves A/B could fail
#
# Set SKIP_BUILD=1 to reuse existing binaries.
#
# STATIC_FROM=<dir> skips the two static runs (A) - each runs HotSpot once per
# scheduling round, ~20 min apiece on graph3 - and takes the static table and
# ledger from <dir> instead: traffic_baseline.txt + task_ledger_baseline.json
# (as compare_runs.sh and compare_variants.sh leave them in PAT_Noxim/bin), or
# test_traffic.txt + task_ledger.json - whichever belongs to the graph being
# checked, so a stale table from another workload is skipped. B and C still run; they
# use resume mode, which has no HotSpot pass and takes seconds.
set -u
cd "$(dirname "$0")/.." || exit 1

GRAPHS=("$@")
[ ${#GRAPHS[@]} -eq 0 ] && GRAPHS=(../applications/graph.xml ../applications/graph3.xml)
OUT=verify_out/step0
rm -rf "$OUT" && mkdir -p "$OUT"
PASS=0; FAIL=0

check() {   # check <label> <0|1>
    if [ "$2" -eq 0 ]; then echo "  [PASS] $1"; PASS=$((PASS+1))
    else echo "  [FAIL] $1"; FAIL=$((FAIL+1)); fi
}

if [ "${SKIP_BUILD:-0}" != 1 ]; then
    echo "==> building baseline_program (new_baseline.cpp) and new_program (new.cpp)"
    verify/build_mapper.sh new_baseline.cpp baseline_program || exit 1
    verify/build_mapper.sh new.cpp new_program || exit 1
fi

run() {   # run <binary> <dest-dir> <args...>
    local bin=$1 dest=$2; shift 2
    mkdir -p "$dest"
    env -u MAPPER_ALPHA -u MAPPER_BETA -u MAPPER_JIT \
        "./$bin" "$@" > "$dest/stdout.log" 2> "$dest/stderr.log"
    local rc=$?
    cp mapping/test_traffic.txt mapping/task_ledger.json "$dest/" 2>/dev/null
    return $rc
}

same() {   # same <dirA> <dirB>
    cmp -s "$1/test_traffic.txt" "$2/test_traffic.txt" &&
    cmp -s "$1/task_ledger.json" "$2/task_ledger.json"
}

for g in "${GRAPHS[@]}"; do
    name=$(basename "$g" .xml)
    echo
    echo "==> $name"

    # --- A. static --------------------------------------------------------
    if [ -n "${STATIC_FROM:-}" ]; then
        mkdir -p "$OUT/$name/static_baseline"
        # Candidates, in order: compare_variants.sh / compare_runs.sh rewrite
        # traffic_baseline.txt on every run, so it is the most likely to be
        # current; a stray test_traffic.txt may belong to another workload.
        # The first pair that belongs to THIS graph (every row a 6-field
        # traffic row, the ledger holding exactly the graph's applications) wins.
        found=""
        for pair in "traffic_baseline.txt task_ledger_baseline.json" "test_traffic.txt task_ledger.json"; do
            set -- $pair
            [ -f "$STATIC_FROM/$1" ] && [ -f "$STATIC_FROM/$2" ] || continue
            cp "$STATIC_FROM/$1" "$OUT/$name/static_baseline/test_traffic.txt"
            cp "$STATIC_FROM/$2" "$OUT/$name/static_baseline/task_ledger.json"
            if python3 - "$g" "$OUT/$name/static_baseline" "$1" <<'PY'
import json, re, sys
graph, d, src = sys.argv[1], sys.argv[2], sys.argv[3]
apps_in_graph = len(set(re.findall(r'<node title="t(\d+)_', open(graph).read())))
bad = [l for l in open(f"{d}/test_traffic.txt")
       if l.strip() and not l.startswith("%") and len(l.split()) < 6]
ledger = json.load(open(f"{d}/task_ledger.json"))
n = len(ledger.get("apps", []))
if bad or n != apps_in_graph:
    print(f"  skipping {src}: {n} apps in its ledger vs {apps_in_graph} in the "
          f"graph, {len(bad)} malformed rows (another workload's table)")
    sys.exit(1)
PY
            then
                found=$1
                break
            fi
        done
        if [ -z "$found" ]; then
            rm -f "${OUT:?}/${name:?}/static_baseline/test_traffic.txt" \
                  "${OUT:?}/${name:?}/static_baseline/task_ledger.json"
            echo "  [FAIL] A static: STATIC_FROM=$STATIC_FROM holds no static table for $name."
            echo "         Create it once (runs HotSpot, ~20 min on graph3), from pair_algorithm/:"
            echo "             ./new_program $g > /dev/null"
            echo "             mkdir -p $STATIC_FROM && cp mapping/test_traffic.txt mapping/task_ledger.json $STATIC_FROM/"
            echo "         or drop STATIC_FROM to run the full step 0."
            exit 1
        fi
        echo "  [SKIP] A static: reusing $(wc -l < "$OUT/$name/static_baseline/test_traffic.txt") rows of $STATIC_FROM/$found (quick mode, verified to belong to $name)"
    else
        run baseline_program "$OUT/$name/static_baseline" "$g"; rb=$?
        run new_program      "$OUT/$name/static_new"      "$g"; rn=$?
        check "A static: both mappers exit cleanly (baseline=$rb new=$rn)" $(( rb || rn ))
        same "$OUT/$name/static_baseline" "$OUT/$name/static_new"
        check "A static: traffic table and ledger byte-identical ($(wc -l < "$OUT/$name/static_new/test_traffic.txt") rows)" $?
    fi

    # --- B. resume --------------------------------------------------------
    python3 verify/make_resume.py "$OUT/$name/static_baseline/task_ledger.json" \
        "$OUT/$name/resume.txt"
    RARGS=(--resume "$OUT/$name/resume.txt" --start 100 --epoch 100 --epoch-index 1)
    run baseline_program "$OUT/$name/resume_baseline" "$g" "${RARGS[@]}"; rb=$?
    run new_program      "$OUT/$name/resume_new"      "$g" "${RARGS[@]}"; rn=$?
    check "B resume: both mappers exit cleanly (baseline=$rb new=$rn)" $(( rb || rn ))
    same "$OUT/$name/resume_baseline" "$OUT/$name/resume_new"
    check "B resume: traffic table and ledger byte-identical ($(wc -l < "$OUT/$name/resume_new/test_traffic.txt") rows)" $?

    # explicit default weights must equal no weights at all
    run new_program "$OUT/$name/resume_explicit" "$g" "${RARGS[@]}" --alpha 1 --beta 0
    same "$OUT/$name/resume_baseline" "$OUT/$name/resume_explicit"
    check "B resume: explicit --alpha 1 --beta 0 identical to baseline" $?

    # --- C. non-vacuity ---------------------------------------------------
    # alpha = -1 prefers the LARGEST footprint. If the objective is really
    # wired into the search, placements must change; if they don't, A and B
    # above prove nothing.
    run new_program "$OUT/$name/resume_inverted" "$g" "${RARGS[@]}" --alpha -1
    ! same "$OUT/$name/resume_baseline" "$OUT/$name/resume_inverted"
    check "C a different objective (--alpha -1) changes placement" $?
done

echo
echo "---- STEP 0: $PASS passed, $FAIL failed"
echo "     outputs kept in $OUT/ for inspection"
[ "$FAIL" -eq 0 ]
