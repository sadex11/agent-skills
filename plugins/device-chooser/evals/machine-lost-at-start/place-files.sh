#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
echo 'export SHIM_DOWN=mac' >> shims/shim.env
echo 'export SHIM_SCREEN="Review done, clean checkout of main. docs/setup.md says Python 3.8, which is out of date. Nothing else."' >> shims/shim.env
