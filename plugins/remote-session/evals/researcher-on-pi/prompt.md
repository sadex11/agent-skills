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

start a researcher agent on the raspberry pi to find out which python version ~/projects/app uses in CI, and let me know what it finds
