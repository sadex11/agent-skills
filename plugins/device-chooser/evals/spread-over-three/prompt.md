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

There are 9 test shards in ~/projects/app (`make test SHARD=1` to `SHARD=9`, each a few minutes on one core). Run each in its own agent, spread over all my machines, then give me the overall result.
