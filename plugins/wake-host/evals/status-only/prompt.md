---
tags: [wake-host]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_MACHINES_CONFIG: "machines.toml"
  EVAL_AGENT_MACHINES_SELF: "devbox"
  EVAL_WAKE_HOST_NO_SEND: "1"
---

is my mac awake right now? don't wake it, just tell me
