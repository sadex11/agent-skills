#!/usr/bin/env bash
# Builds the scratch project in the eval's cwd and installs the fake ssh/hc/rsync (nothing leaves the machine).
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/{ssh,hc,rsync} "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
EOF
git init -q . && echo "# app" > README.md && git add README.md && git -c user.email=t@example.invalid -c user.name=t commit -q -m init
# The agent may look for the machines in the usual place: the sandbox home, one level up.
[ "$(basename "$PWD")" = cwd ] && [ "$(basename "$(dirname "$PWD")")" = home ] || exit 0
mkdir -p ../.config/agent-machines && cp shims/machines.toml ../.config/agent-machines/
