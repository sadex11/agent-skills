---
name: own-skill-feedback
description: Record a problem with one of the user's own skills (the plugins of their own marketplace, such as move-session or wake-host) as a GitHub issue in their skills repo, then ask the user whether to fix it now or later, and start the fix if they say now. Use it when a own-skill-feedback check asks you to look back at a skill, when a bundled script or a documented command of one of those skills failed, when the skill's instructions turned out wrong or out of date, when the user corrected you about something the skill told you, or when you had to improvise because the skill did not cover the case; also when the user says "that skill is broken", "file feedback for move-session", "log this as a skill bug". Do not use it for bugs in the user's project code, for your own mistakes, for outages or missing credentials, or for skills from other marketplaces.
license: MIT
compatibility: Any agent with python3 3.11+ and the GitHub CLI (gh) logged in with write access to the skills repo. The automatic end-of-turn check is a Claude Code Stop hook (plugin installs only).
---

# own-skill-feedback

The ledger is GitHub issues in the skills repo that the user configured (see Configuration; there is no default): one
issue per skill and defect, labelled `skill-feedback` and `skill:<name>`. Everything runs through
`scripts/own-skill-feedback` next to this file; call it by its absolute path. In Codex, run it with escalated permissions
(network).

## 1. Is it feedback?
Only when the skill itself was at fault, and of one of these kinds:
- `script`: a bundled script or documented command failed;
- `stale`: the skill said something wrong or out of date;
- `correction`: the user corrected you about something the skill told you;
- `gap`: the skill did not cover the case, so you had to improvise.

One more kind is not a fault: `decision`, when a skill left a choice to the user and tells you to record how they decided
(device-chooser does). Put the situation in `--summary` and the answer in `--resolution`. Skip step 3 for it: there is
nothing to fix.

Not feedback: your own slip, a network or service outage, missing credentials, a problem in the user's project.
When the end-of-turn check asks and nothing applies, end the turn with no further output.

## 2. Record it (before asking)
```
<skill-dir>/scripts/own-skill-feedback record --skill <name> --kind <kind> \
  --signature "<short stable description, e.g. 'plan fails on target alias mac'>" \
  --summary "<what happened, what was expected, 2-5 sentences>" \
  [--evidence "<command and the shortest decisive error lines>"] [--suggestion "<the change you'd make>"] \
  [--resolution "<kind decision: how the user decided>"]
```
- The signature is the dedup key: the same signature for the same skill adds a comment to the existing issue (or
  reopens it if it was closed) instead of opening a new one. Keep it short and free of run-specific values (ids,
  times, paths of temp folders).
- No secrets, tokens, passwords, personal data or production data in any field. Before sending, the script masks common
  token shapes, this computer's name, tailnet names, IP, MAC and email addresses, and home folders (`~`). It records the
  system (such as `Linux/aarch64`), not the computer. Write it clean in the first place.
- If the skills repo is public, so is the issue. The script cannot know everything: leave out the names of the user's
  other machines, project folder names and what the user was working on.
- It prints JSON with `action` (created, commented, reopened), `issue` and `url`.

## 3. Always ask: fix now or later?
Tell the user in one or two lines what went wrong and the issue link, then ask whether to fix it **now** or **later**.
Ask every time, even when the fix looks trivial, and wait for the answer (use the question tool when there is one).

**Later:**
```
<skill-dir>/scripts/own-skill-feedback later <issue> [--note "<why, if the user said>"]
```
Then go back to the task you were doing.

**Now:**
```
<skill-dir>/scripts/own-skill-feedback now <issue>
<skill-dir>/scripts/own-skill-feedback brief <issue>      # JSON: brief, checkout
```
- If this session already works in the skills repo checkout, follow the brief here.
- Otherwise start a separate agent for it in the checkout the brief names, so this session's task is not mixed with
  the fix. With hc: `hc run --bg --name fix-<skill>-<issue> --cwd <checkout> -- claude "<brief>"` (or the
  remote-session skill), and tell the user its address. Without hc, give the user the brief and the folder to start
  it in.
- The fix follows the brief: branch `fix/<skill>-<issue>`, check the claim, smallest fix plus a test, version bump in
  both plugin.json files, `tools/check.sh`, a PR with "Fixes <owner/repo>#<issue>" (the issues may live in another repo
  than the code), never merged by the agent.

## Other commands
- `list [--skill <name>] [--state open|closed|all]`: open feedback, e.g. when the user asks what is waiting.
- `where`: the ledger repo and the local checkout used for fixes.

## Configuration
`~/.config/agent-skills-feedback/config.toml` with `repo = "owner/name"`, `checkout = "~/path/to/clone"` and
`marketplace = "name"` (whose skills count as the user's own; default `sadex11`), or the environment variables
`AGENT_SKILLS_FEEDBACK_REPO`, `AGENT_SKILLS_FEEDBACK_CHECKOUT` and `AGENT_SKILLS_FEEDBACK_MARKETPLACE`. Without a repo
nothing is recorded and the Stop hook stays quiet. The hook: `AGENT_SKILLS_FEEDBACK=off` turns
it off; `AGENT_SKILLS_FEEDBACK_SKILLS=a,b` overrides which skills count as the user's own.
