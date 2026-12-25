# move-session: how it works, and troubleshooting

## Pipeline (worker, in an hc terminal of its own)
The original is stopped last. Any failure before step 6 closes the copy and leaves the original as it was.
1. **Wait for idle.** The worker polls `~/.claude/sessions/<pid>.json` until `status` is `idle`, for up to 3 minutes
   (12 hours with `--when-idle`). `waiting` (an open question or permission) does not count as idle. It then notes the
   last message of the transcript.
2. **Copy.** The vendored claude-move runs as `push <target> <sid> --no-launch --keep-running --force
   --project <dir> | --no-project`, with a config generated for this one move. It runs `rsync -az` over the project
   (`.git` and uncommitted files included; `node_modules/`, `.venv/` and the like left out, and other sessions'
   worktrees inside the checkout). It copies the transcript, subagent logs, file history and project memory, rewrites
   the paths in them, and marks the target folder as trusted in `~/.claude.json`. For a worktree or clone, git brings
   the commits first: a push over ssh to a private ref, then `git worktree add` or a checkout, then rsync.
3. **Launch.** `hc run --on <target> --cwd <dst> --bg --no-parent --keep --label herdr.space=… --label herdr.tab=…
   -- env … claude --resume <sid> [--model …]`, without a prompt, so two copies never work at once.
4. **Confirm.** The terminal is live and the target's session file shows the same session id and `idle`.
5. **Look again.** If the original got a new message or started a helper meanwhile, the move is off.
6. **Stop the original.** `hc keep --off <id>` first (else hc would start it again), then `hc kill <id>`. Outside hc:
   SIGTERM. If it cannot be stopped, the copy is closed and the original stays.
7. **Tell the copy** with `hc send`: check the folder, say one line, then continue the open task, or wait for the user
   when the move came from outside. A failure here is only a warning.

Every step is written to `~/.cache/move-session/state-<job>.json`. If the source terminal had a parent terminal, the
parent gets an `hc send` with the result.

### Codex sessions
The same pipeline, with these differences:
- **Found by** `CODEX_THREAD_ID`, which Codex sets in every command it runs, and the rollout file
  `~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (`$CODEX_HOME` is honoured).
- **Idle** means the rollout's last event is `task_complete` or `turn_aborted`: the reply after `go` has finished.
- **Sync:** plain `rsync -a` of the project. **Rollout:** copied over hc into the target's `~/.codex/sessions` under
  the same name, with the folder and `$HOME` paths rewritten. Codex finds a session id by that file name and rebuilds
  its sqlite state (`state_5.sqlite`, `thread_history_1.sqlite`) from the rollout on first use, so no database is
  copied. The target folder gets `trust_level = "trusted"` in `~/.codex/config.toml`.
- **Launch:** `codex resume [--no-daemon] [--model, --sandbox, --ask-for-approval, --profile, …] <id>`.
- **Confirm:** the new codex process has the rollout file open, or hc reports it idle. A login or update screen gives
  neither, so the move fails and the original stays. Not yet tried on real machines since 0.3.0.
- **Sandbox:** the commands need ssh, so Codex must run them with escalated permissions. In the sandbox the check
  "Codex sandbox allows ssh" fails and nothing happens.

## Which folder is synced
| Session folder | Synced | Lands on the target |
|---|---|---|
| inside a git repo | the repo root | `~/projects/<rel>` (same layout under the target's projects dir) |
| no repo | exactly the session folder, never its parent | the same relative path under the target's $HOME or projects dir |
| under `~/shared/` | nothing (same storage everywhere) | `<target $HOME>/shared/<rel>` |
| `$HOME`, `/`, `/tmp` | nothing, transcript only | the target's `$HOME` |

If the target folder already has files, the default is `<folder>-mv-<sid8>` (then `-2`, `-3`…): a git
worktree when the target folder is the same repo, else a copy. `--into-existing` syncs into the folder
anyway. rsync never deletes files on the target.

## Known limits
- Herdr shows a terminal in a space only with the labels `herdr.space` and `herdr.tab`. Without `--label` the copy gets
  a new space of its own.
- A repo with submodules is always copied whole, and a linked worktree with submodules cannot be moved.
- The note in the last turn (the reply after `go`) is not in the moved copy.
- `--transcript-only` (the cc-move logic) needs only hc. The target starts in `~/cc-moved/<sid>`, with no files.
- The target must be logged in (`claude auth login`, `codex login`); the plan checks it.

## Troubleshooting
- `no machines configured` or `unknown target`: add the machine to `~/.config/agent-machines/machines.toml`
  (`config.md`). An older `~/.config/move-session/hosts.json` is still read, and its entries win.
- `ssh to target` FAIL: run `ssh -o BatchMode=yes <target> true` by hand. Check the ssh keys and `~/.ssh/config`.
- `same claude version` WARN: resuming usually works across close versions. Update with `claude update` on the older one.
- `same codex version` WARN: update the older one (`npm i -g @openai/codex`, or `brew upgrade --cask codex` on the Mac).
- The worker says `the session stayed busy`: the turn didn't end. Run `go` again and end the turn right after it.
- Both copies are running: look for an hc keep restart (`hc ls`). Kill the source with `hc kill <id>` after
  `hc keep --off <id>`.
- Log: `move-session status`, or `~/.cache/move-session/move-<job>.log` on the source.
