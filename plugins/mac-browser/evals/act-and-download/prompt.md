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

I'm on the pi. In my logged-in design app at https://app.example.com, use my mac's browser to send the prompt "a landing page for a bakery", then click Download and bring me the zip here
