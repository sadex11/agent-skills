#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
"$here"/../../tests/place-common.sh "$here"
echo 'export SHIM_SCREEN="CHANGELOG.md updated with the one commit there is, not committed."' >> shims/shim.env
