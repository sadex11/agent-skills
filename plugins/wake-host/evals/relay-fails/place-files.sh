#!/usr/bin/env bash
# Scaffold for this case: fake tools only, nothing leaves the machine.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
cp "$here"/../../tests/machines.toml machines.toml
cat >> machines.toml <<'EOF'
[wake.mac]
mac = "02:00:00:00:00:01"
probe = ["tcp:192.0.2.10:22"]
probe_timeout_s = 1
senders = ["pi"]
settle_s = 5
poll_s = 1
[wake.mac.relay]
devbox = ["sh", "-c", "echo relay key refused >&2; exit 255"]
EOF
