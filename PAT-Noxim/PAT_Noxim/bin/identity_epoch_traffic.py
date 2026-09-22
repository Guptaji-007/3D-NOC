#!/usr/bin/env python3
"""Identity "generator" used only for the equivalence baseline test.

Copies --candidate to --output unchanged, ignoring runtime state entirely.
Used to prove that chunked sc_start + reloadTraffic() is transparent: if the
dynamic loop reloads the EXACT SAME table every epoch, the run must produce
results identical to one continuous static run. This isolates the epoch/
reload machinery from the generator's decision logic.
"""
import argparse
import shutil

p = argparse.ArgumentParser()
p.add_argument("--state")
p.add_argument("--candidate", required=True)
p.add_argument("--output", required=True)
p.add_argument("--epoch-cycles")
args, _ = p.parse_known_args()
shutil.copyfile(args.candidate, args.output)
print(f"identity: copied {args.candidate} -> {args.output} unchanged")
