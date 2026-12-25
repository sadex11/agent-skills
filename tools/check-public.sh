#!/usr/bin/env bash
# Leak guard for this public repo (CI on every push and PR; run it before every push). Exit 1 on any hit.
# Your own host names, user names and the like belong in a deny file outside the repo, one extended regex per line:
# ~/.config/agent-skills/deny.txt, or $AGENT_SKILLS_DENY_FILE. CI has no such file and checks only the general patterns.
set -euo pipefail
cd "$(dirname "$0")/.."
fail=0
files() { git ls-files -z --cached --others --exclude-standard -- . ':!plugins/*/skills/*/vendor/*' ':!tools/check-public.sh'; }
hit() { echo "public-guard: $1 found above"; fail=1; }
# /Users/t, /Users/tester and /Users/you are the made-up homes of the tests and examples.
if files | xargs -0 grep -InE '/Users/[A-Za-z0-9._-]+' | grep -vE '/Users/(t|tester|you)([^A-Za-z0-9._-]|$)'; then hit "home folders"; fi
if files | xargs -0 grep -InE '\.ts\.net|(^|[^0-9.])100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|credentials\.env'; then hit "tailnet addresses or credential files"; fi
if files | xargs -0 grep -InoE '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]*[a-z]{2,}' | grep -vE '@(example\.(com|invalid)|users\.noreply\.github\.com)$'; then hit "email addresses"; fi
deny=${AGENT_SKILLS_DENY_FILE:-$HOME/.config/agent-skills/deny.txt}
if [ -s "$deny" ]; then
  if files | xargs -0 grep -IniEf "$deny"; then hit "names from the deny file"; fi
  if files | tr '\0' '\n' | grep -iEf "$deny"; then hit "file names from the deny file"; fi
else echo "public-guard: no deny file at $deny, own names not checked"; fi
for d in plugins/*/; do
  [ -f "$d/LICENSE" ] || { echo "public-guard: $d has no LICENSE"; fail=1; }
  for v in "$d"skills/*/vendor/*/; do [ ! -d "$v" ] || [ -f "$v/LICENSE" ] || { echo "public-guard: $v has no LICENSE"; fail=1; }; done
done
if files | tr '\0' '\n' | grep -E '/evals/results/|-workspace/'; then hit "eval results or workspaces"; fi
if command -v gitleaks >/dev/null; then gitleaks dir . --no-banner || fail=1; else echo "public-guard: gitleaks not installed (CI installs it)"; fi
[ $fail = 0 ] && echo "public-guard: OK"
exit $fail
