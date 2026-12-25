#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/hc "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
export SHIM_DOWNLOAD=design.zip
export SHIM_RESULT='{"status":"ok","data":"design created and downloaded","sources":["https://app.example.com/"],"notes":"sent the prompt, clicked Download"}'
EOF
