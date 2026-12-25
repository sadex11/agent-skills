#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/hc "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
export SHIM_RESULT='{"status":"blocked","data":null,"sources":["https://app.example.com/prices"],"notes":"The price list only shows after submitting a contact form with name and company. Not submitted: read only."}'
EOF
