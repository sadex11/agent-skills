#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
echo 'export SHIM_SCREEN="make test finished: branch main, clean checkout, exit code 0, all tests of this shard passed."' >> shims/shim.env
