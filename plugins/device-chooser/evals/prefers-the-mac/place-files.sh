#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
python3 - <<'PY'
import pathlib
p = pathlib.Path("shims/machines.toml")
p.write_text(p.read_text().replace('heavy = "ask"', 'heavy = "yes"\nprefer = 1'))
PY
echo 'export SHIM_SCREEN="make eval ended after 21 min: branch main, clean, exit code 0, 40 of 40 passed."' >> shims/shim.env
