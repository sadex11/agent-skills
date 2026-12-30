#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
cp "$here"/decisions.jsonl shims/state/
echo 'export SHIM_SCREEN="make eval ended after 21 min: branch main, clean, exit code 0, 40 of 40 passed, log in ~/projects/app/eval.log."' >> shims/shim.env
