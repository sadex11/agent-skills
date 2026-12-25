---
tags: [move-session]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_MACHINES_CONFIG: "shims/machines.toml"
  EVAL_MOVE_SESSION_DRY: "1"
  EVAL_MOVE_SESSION_SHIMS: shims
---

move this session over to my other box
