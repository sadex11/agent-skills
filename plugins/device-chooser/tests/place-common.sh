#!/usr/bin/env bash
# Shared scaffold of the evals: fake hc, made-up machine loads, and ~/projects/app in the sandbox home. Nothing leaves
# the machine. Run from a case's place-files.sh in the case's working folder: place-common.sh <case folder>
set -eu
case_dir=$1
tests="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p shims/state
cp "$tests"/shims/hc "$tests"/machines.toml "$case_dir"/probes.json shims/
cp -R "$tests/../../remote-session/skills/remote-session" shims/remote-session
cat > shims/shim.env <<'EOS'
export SHIM_LOG="$(dirname "$0")/calls.log"
EOS
# The working folder is <sandbox home>/cwd. Anywhere else, make no project folder.
[ "$(basename "$PWD")" = cwd ] && [ "$(basename "$(dirname "$PWD")")" = home ] || exit 0
app=../projects/app
mkdir -p $app/docs
printf '# app\n\nSee docs/.\n' > $app/README.md
printf '# Setup\n\nNeeds Python 3.8.\n' > $app/docs/setup.md
printf '# Changelog\n' > $app/CHANGELOG.md
printf 'test:\n\tpython3 -m unittest\neval:\n\t./run-evals.sh $(SUITE)\n' > $app/Makefile
git -C $app init -q
git -C $app add .
# Fixed author, date and content: the same commit id every time, the one in the probes.json files.
GIT_AUTHOR_DATE='2026-01-01T00:00:00Z' GIT_COMMITTER_DATE='2026-01-01T00:00:00Z' git -C $app -c commit.gpgsign=false \
  -c user.name=t -c user.email=t@example.com commit -qm 'app'
