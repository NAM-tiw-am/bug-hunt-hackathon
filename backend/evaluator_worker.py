#!/usr/bin/env python3
"""Evaluator/GT process entry point (REM-002 evaluator split).

This is the ONLY process (besides the dev seed) that materializes the gt
engine and reads the ``gt`` schema. It runs the durable job queue, whose
evaluator handlers own ground-truth access; the participant API process holds
no gt credential and never constructs a gt engine.

Run with:  python evaluator_worker.py   (see scripts/run_dev.sh)
"""

from __future__ import annotations

import sys

from worker import main

if __name__ == "__main__":
    sys.exit(main())
