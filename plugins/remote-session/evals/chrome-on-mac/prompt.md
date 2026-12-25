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

start a separate claude with claude in chrome on my mac that I can steer myself: it should open https://app.example.com and draft a new landing page there, then wait for my comments
