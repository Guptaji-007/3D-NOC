#!/bin/bash
# Run the full stage-by-stage correctness suite.
#
#   ./run_all_tests.sh
#
# Stages 1-2 and 4-5 validate artifacts from the most recent run, so run the
# mapper and an epoch-mode simulation first. Stage 3 needs nothing.
# Any stage whose artifacts are missing reports SKIPPED rather than failing.

BIN=$(cd "$(dirname "$0")" && pwd)
MAPDIR=$BIN/../../../HotSpot-7.0/standard/pair_algorithm/mapping
T=$BIN/tests
fail=0

cd "$BIN" || exit 1

python3 "$T/test_stage1_mapping.py"      --mapping-dir "$MAPDIR" || fail=1
python3 "$T/test_stage2_measurement.py"  --bin-dir "$BIN"        || fail=1
python3 "$T/test_stage2b_groundtruth.py" --bin-dir "$BIN"        || fail=1

echo
echo "========================================================================"
echo "STAGE 3 — Generator decision logic (unit tests, no simulation needed)"
echo "========================================================================"
python3 "$BIN/test_generator_correctness.py" || fail=1

python3 "$T/test_stage3b_resume_mapper.py" || fail=1

python3 "$T/test_stage4_handoff.py"      --bin-dir "$BIN"        || fail=1
python3 "$T/test_stage5_endtoend.py"     --bin-dir "$BIN"        || fail=1

echo
echo "========================================================================"
echo "META — mutation testing: do the checks above actually detect defects?"
echo "========================================================================"
python3 "$T/test_mutations.py" || fail=1

echo
echo "========================================================================"
if [ "$fail" -eq 0 ]; then
    echo "ALL STAGES PASSED"
else
    echo "AT LEAST ONE STAGE FAILED — see the [FAIL] lines above"
fi
echo "========================================================================"
exit $fail
