#!/usr/bin/env bash
# Show upstream changes of a vendored claude-move and recopy at a new pinned commit.
# Usage: tools/update-vendor.sh <sha>   (then update VENDOR.md and run tools/check.sh)
set -euo pipefail
sha=${1:?usage: update-vendor.sh <sha>}
dst="$(cd "$(dirname "$0")/.." && pwd)/plugins/move-session/skills/move-session/vendor/claude-move"
old=$(grep -oE '[0-9a-f]{40}' "$dst/../VENDOR.md" | head -1)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
git clone -q https://github.com/legifx/claude-move.git "$tmp/cm"
git -C "$tmp/cm" diff --stat "$old" "$sha" -- bin claude_move LICENSE
git -C "$tmp/cm" checkout -q "$sha"
rm -rf "$dst"/bin "$dst"/claude_move
cp -r "$tmp/cm"/{bin,claude_move,LICENSE,README.md,pyproject.toml} "$dst/"
find "$dst" -name __pycache__ -prune -exec rm -rf {} +
sed -i.bak "s/$old/$sha/" "$dst/../VENDOR.md" && rm -f "$dst/../VENDOR.md.bak"
echo "vendored claude-move now at $sha; review the diff above, run tools/check.sh"
