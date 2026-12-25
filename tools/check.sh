#!/usr/bin/env bash
# Repo checks for every PR (no model calls): manifests in sync, skills portable, unit tests.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 - <<'PY'
import json, re, sys, pathlib
root = pathlib.Path(".")
err = []
claude = json.loads((root / ".claude-plugin/marketplace.json").read_text())
codex = json.loads((root / ".agents/plugins/marketplace.json").read_text())
c_names = {p["name"]: p["source"] for p in claude["plugins"]}
x_names = {p["name"]: p["source"]["path"] for p in codex["plugins"]}
if c_names != x_names:
    err.append(f"marketplaces differ: claude={c_names} codex={x_names}")
dirs = {f"./{d.as_posix()}" for d in (root / "plugins").iterdir() if d.is_dir()}
if set(c_names.values()) != dirs:
    err.append(f"marketplace sources {sorted(c_names.values())} != plugin dirs {sorted(dirs)}")
PORTABLE = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
for sk in root.glob("plugins/*/skills/*/SKILL.md"):
    txt = sk.read_text()
    m = re.match(r"^---\n(.*?)\n---\n", txt, re.S)
    if not m:
        err.append(f"{sk}: no frontmatter"); continue
    keys = {ln.split(":", 1)[0].strip() for ln in m.group(1).splitlines() if re.match(r"^[A-Za-z-]+:", ln)}
    fm = dict(ln.split(":", 1) for ln in m.group(1).splitlines() if re.match(r"^[A-Za-z-]+:", ln))
    if fm.get("name", "").strip() != sk.parent.name:
        err.append(f"{sk}: name must equal dir {sk.parent.name}")
    if not 0 < len(fm.get("description", "").strip()) <= 1024:
        err.append(f"{sk}: description must be 1..1024 chars")
    if keys - PORTABLE:
        err.append(f"{sk}: non-portable frontmatter {sorted(keys - PORTABLE)}")
    if "CLAUDE_PLUGIN_ROOT" in txt:
        err.append(f"{sk}: uses ${{CLAUDE_PLUGIN_ROOT}}; use paths relative to the skill")
    if len(txt.splitlines()) > 500:
        err.append(f"{sk}: over 500 lines")
# npx skills (skills.sh): it searches each "paths" entry 3 levels deep and keeps only the first skill of a name.
sh = json.loads((root / "skills.sh.json").read_text())
if sh.get("paths") != ["./plugins"]:
    err.append("skills.sh.json: paths must be [\"./plugins\"]")
names = [sk.parent.name for sk in root.glob("plugins/*/skills/*/SKILL.md")]
if len(names) != len(set(names)):
    err.append(f"skill names must be unique across plugins (npx keeps one): {sorted(names)}")
for pj in root.glob("plugins/*/.claude-plugin/plugin.json"):
    a = json.loads(pj.read_text()); b = json.loads((pj.parent.parent / "plugin.json").read_text())
    if (a["name"], a.get("version")) != (b["name"], b.get("version")):
        err.append(f"{pj}: name/version differ from Codex plugin.json")
# Files that several self-contained skills carry as identical copies (the shared machines config).
for shared in ("scripts/agent_machines.py", "references/config.md"):
    copies = sorted(root.glob(f"plugins/*/skills/*/{shared}"))
    if len({c.read_bytes() for c in copies}) > 1:
        err.append(f"copies of {shared} differ: {[str(c) for c in copies]}")
if err:
    print("\n".join("check: " + e for e in err)); sys.exit(1)
print("check: manifests and skills OK")
PY
if command -v claude >/dev/null; then claude plugin validate . --strict; else echo "check: claude CLI missing, validate skipped"; fi
for t in plugins/*/tests; do [ -d "$t" ] && python3 -m unittest discover -s "$t"; done
echo "check: all OK"
