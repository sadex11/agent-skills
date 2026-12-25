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

spin up another claude on the other box to run the test suite while we keep going here
