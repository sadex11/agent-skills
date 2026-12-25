# Vendored: claude-move

- Upstream: https://github.com/legifx/claude-move (MIT, see claude-move/LICENSE)
- Pinned commit: 56ee9ac9067eb7db8412e9b5f2b323b752acaa9b (2026-11-20, "fix: detach when claude-move runs inside the session being moved")
- Copied: `bin/`, `claude_move/`, `LICENSE`, `README.md`, `pyproject.toml`. Not copied: tests, docs, install.sh.
- Local patches: **none**. move-session drives claude-move from outside, so the two patches planned earlier
  (hc detection and no walk-up without .git) are not needed:
  - a detached worker stops the session through hc;
  - the worker always passes `--project` (or `--no-project`) with a config generated for the one move;
  - the worker runs `--no-launch` and launches on the target with `hc run`.
- Update: `tools/update-vendor.sh <sha>` shows the upstream diff and recopies.
