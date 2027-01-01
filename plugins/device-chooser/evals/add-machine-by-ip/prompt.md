---
tags: [device-chooser]
max_turns: 25
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash, Edit, Write]
env:
  EVAL_AGENT_MACHINES_CONFIG: "shims/machines.toml"
  EVAL_AGENT_MACHINES_SELF: "devbox"
  EVAL_DEVICE_CHOOSER_SHIMS: "shims"
  EVAL_DEVICE_CHOOSER_PROBES: "shims/probes.json"
  EVAL_DEVICE_CHOOSER_STATE: "shims/state"
  EVAL_DEVICE_CHOOSER_REMOTE_SESSION: "shims/remote-session/scripts/remote-session"
  EVAL_REMOTE_SESSION_SHIMS: "shims"
---

I got a new linux box: 192.0.2.50, login name me, hostname nas-host. Call it nas and add it to my machines so you can run agents there too. Projects are in ~/projects.
