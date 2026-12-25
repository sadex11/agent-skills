#!/usr/bin/env bash
# Scaffold a plugin with one skill. Usage: tools/new-plugin.sh <name>
set -euo pipefail
name=${1:?name}
cd "$(dirname "$0")/.."
d=plugins/$name; [ -e "$d" ] && { echo "$d exists"; exit 1; }
mkdir -p "$d/.claude-plugin" "$d/skills/$name/scripts"
for f in "$d/.claude-plugin/plugin.json" "$d/plugin.json"; do
  printf '{\n  "name": "%s",\n  "version": "0.1.0",\n  "description": "TODO",\n  "author": { "name": "sadex11" },\n  "license": "MIT"\n}\n' "$name" > "$f"
done
printf -- '---\nname: %s\ndescription: TODO what it does and when to use it\nlicense: MIT\n---\n\n# %s\n' "$name" "$name" > "$d/skills/$name/SKILL.md"
cp LICENSE "$d/LICENSE"
python3 - "$name" "./$d" <<'PY'
import json, sys
name, src = sys.argv[1], sys.argv[2]
for path, entry in ((".claude-plugin/marketplace.json", {"name": name, "source": src, "description": "TODO"}),
                    (".agents/plugins/marketplace.json", {"name": name, "source": {"source": "local", "path": src}})):
    m = json.load(open(path)); m["plugins"].append(entry); json.dump(m, open(path, "w"), indent=2); open(path, "a").write("\n")
PY
echo "created $d; fill in descriptions, then tools/check.sh"
