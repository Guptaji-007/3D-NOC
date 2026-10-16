#!/usr/bin/env python3
"""Epoch 'generator' that never changes anything.

Lets the STATIC schedule run through Noxim's epoch loop purely so Noxim writes
a runtime state (including per-tile energy) every epoch - the static run then
gets the same per-epoch measurements as the dynamic ones. Exiting non-zero
makes Noxim keep the current table; reload is atomic, so the static table is
never touched.
"""
import sys

sys.exit(1)
