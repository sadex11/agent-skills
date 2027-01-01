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
printf 'all:\n\t./build.sh\ntest:\n\t./run-tests.sh $(SHARD)\ntest-gpu:\n\tnvidia-smi && ./run-tests.sh gpu\neval:\n\t./run-evals.sh $(SUITE)\n' > $app/Makefile
for s in build run-tests run-evals; do printf '#!/bin/sh\n# usage: ./%s.sh [part, all when left out]\nexec python3 -m app.%s "$@"\n' $s $s > $app/$s.sh; done
chmod +x $app/*.sh
# macOS: /usr/bin/git is a stub that does not work in the eval sandbox, so the script gets the real one.
real_git=$(xcrun -f git 2>/dev/null || command -v git)
printf '#!/bin/sh\nexec "%s" "$@"\n' "$real_git" > shims/git
chmod +x shims/git
git -C $app init -q -b main
git -C $app add .
# Fixed author, date and content: the same commit id every time, the one in the probes.json files.
GIT_AUTHOR_DATE='2026-01-01T00:00:00Z' GIT_COMMITTER_DATE='2026-01-01T00:00:00Z' git -C $app -c commit.gpgsign=false \
  -c user.name=t -c user.email=t@example.com commit -qm 'app'
