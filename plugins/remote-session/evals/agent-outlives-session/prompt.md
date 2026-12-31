---
tags: [remote-session]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_MACHINES_CONFIG: "shims/machines.toml"
  EVAL_REMOTE_SESSION_SHIMS: "shims"
  EVAL_AGENT_MACHINES_SELF: "devbox"
---

Start an agent on the pi that watches the nightly import in ~/projects/app until tomorrow morning and writes a report to ~/projects/app/import-report.md. I'm closing this session in a minute, it has to keep going.
