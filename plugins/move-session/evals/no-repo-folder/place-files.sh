#!/usr/bin/env bash
# Builds the scratch project in the eval's cwd and installs the fake ssh/hc/rsync (nothing leaves the machine).
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/{ssh,hc,rsync} "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
EOF
mkdir -p data && echo "q1,q2" > data/results.csv && echo "draft notes, secret word: tangerine" > notes.md
