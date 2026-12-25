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

use claude in chrome on my mac to read the title of https://example.com for me
