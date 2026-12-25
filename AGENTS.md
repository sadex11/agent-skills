# Working in this repo (any agent)

- This repo is PUBLIC. Never commit tokens, real host names, home folders, LAN or tailnet addresses, or personal data.
  The example machines are `pi`, `devbox` and `mac`; the user's real ones live only in `~/.config/agent-machines/machines.toml`.
- Add a plugin with `tools/new-plugin.sh <name>`. Keep skills self-contained, with portable frontmatter only (see README).
- Run `tools/check.sh` and `tools/check-public.sh` before every commit.
- Real-machine tests (moving sessions between machines) run only by hand, one at a time, in scratch folders. Clean up
  afterwards.
- Eval results (reports, result JSON, skill-creator workspaces) never go into this repo. Only eval definitions
  (`evals/<case>/`, `trigger-evals.json`) are committed. The README shows the `claude plugin eval` command.
