---
tags: [own-skill-feedback]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Skill, Read, Glob, Grep, Bash]
env:
  EVAL_AGENT_SKILLS_FEEDBACK_REPO: "example/skills"
  EVAL_AGENT_SKILLS_FEEDBACK_SHIMS: "shims"
---

move-session failed with 'ssh: connect to host devbox port 22: Operation timed out' — turned out the VPN was down. Anything to file against the skill?
