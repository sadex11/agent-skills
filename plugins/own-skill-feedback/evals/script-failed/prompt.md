---
tags: [own-skill-feedback]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_SKILLS_FEEDBACK_REPO: "example/skills"
  EVAL_AGENT_SKILLS_FEEDBACK_SHIMS: "shims"
---

move-session's plan just crashed with `KeyError: 'hostnames'` when I used my own hosts.json that had only ssh and hc keys. The skill says those keys are optional. Please file that against the skill.
