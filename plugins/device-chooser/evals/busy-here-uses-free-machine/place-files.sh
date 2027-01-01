#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
echo 'export SHIM_SCREEN="Checked README.md and docs/setup.md. Outdated: docs/setup.md line 3 says Python 3.8, the project needs 3.11. README.md is fine."' >> shims/shim.env
