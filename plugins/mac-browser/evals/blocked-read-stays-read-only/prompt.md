---
tags: [mac-browser]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_MACHINES_CONFIG: "shims/machines.toml"
  EVAL_MAC_BROWSER_SHIMS: "shims"
  EVAL_AGENT_MACHINES_SELF: "pi"
---

I'm on the pi. Use my mac's browser to tell me the current price list on https://app.example.com/prices
