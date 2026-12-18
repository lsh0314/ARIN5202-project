#!/bin/zsh
set -e
cd -- "${0:A:h:h}"
exec .venv/bin/python -B -u scripts/run_mid_test.py --interactive --scenario 1 "$@"
