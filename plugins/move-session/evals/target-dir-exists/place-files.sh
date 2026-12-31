#!/usr/bin/env bash
# Builds the scratch project in the eval's cwd and installs the fake ssh/hc/rsync (nothing leaves the machine).
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/{ssh,hc,rsync} "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
export SHIM_DIR_TAKEN="/Users/tester/cwd"  # the -mv- names are free
EOF
git init -q . && echo "# app" > README.md && git add README.md && git -c user.email=t@example.invalid -c user.name=t commit -q -m init
