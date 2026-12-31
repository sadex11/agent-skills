#!/usr/bin/env bash
# Builds the scratch project in the eval's cwd and installs the fake ssh/hc/rsync (nothing leaves the machine).
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p shims && cp "$here"/../../tests/shims/{ssh,hc,rsync} "$here"/../../tests/machines.toml shims/
cat > shims/shim.env <<'EOF'
export SHIM_LOG="$(dirname "$0")/calls.log"
export SHIM_TARGET_VERSION="2.0.1 (Claude Code)"
EOF
git init -q . && echo "# app" > README.md && git add README.md && git -c user.email=t@example.invalid -c user.name=t commit -q -m init
# The sandbox has no claude on its PATH, so the script gets one that reports this machine's version.
printf '#!/bin/sh\necho "2.1.300 (Claude Code)"\n' > shims/claude && chmod +x shims/claude
