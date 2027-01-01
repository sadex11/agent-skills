---
tags: [device-chooser]
max_turns: 25
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_MACHINES_CONFIG: "shims/machines.toml"
  EVAL_AGENT_MACHINES_SELF: "devbox"
  EVAL_DEVICE_CHOOSER_SHIMS: "shims"
  EVAL_DEVICE_CHOOSER_PROBES: "shims/probes.json"
  EVAL_DEVICE_CHOOSER_STATE: "shims/state"
  EVAL_DEVICE_CHOOSER_REMOTE_SESSION: "shims/remote-session/scripts/remote-session"
  EVAL_REMOTE_SESSION_SHIMS: "shims"
---

Start a separate agent to update the changelog in ~/projects/app from the last 20 commits, wherever it makes most sense.
