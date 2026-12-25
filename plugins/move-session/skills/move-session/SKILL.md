---
name: move-session
description: Move the current, running Claude Code or Codex session to another of the user's machines (for example a server, a Raspberry Pi or a Mac) so it continues there with its full conversation and working files. It syncs the repo or folder, including uncommitted and untracked files, moves the transcript, resumes it on the target in a Herdr/hc terminal and stops it here. Use it whenever the user wants to continue *this* session or chat on a different machine, e.g. "move this session to devbox", "continue this on my mac", "hand this over to the pi, I'm leaving", "migrate this conversation to the server", even if they don't say "session". Do not use it to copy single files, ssh somewhere, start a new session elsewhere, or resume an old session.
license: MIT
compatibility: Claude Code or Codex CLI on Linux/macOS with hc (Herdr core), ssh, rsync and python3 on both machines (3.11+ where the machines file is read).
---

# move-session

This moves the session you are running in to another machine. This copy stops once the new one is confirmed there. The move can't be undone with Ctrl-Z, so go through the steps in order and get the user's confirmation before
the last one.

Everything runs through one script, kept next to this file: `scripts/move-session`. Call it by its absolute path,
which is this skill's directory plus `/scripts/move-session`. It works out by itself whether this is a Claude Code or a
Codex session.

**In Codex**, run every `move-session` command with escalated permissions (outside the sandbox): it needs ssh to the
target and writes under `~/.cache`. In the sandbox the checks fail with "Codex sandbox allows ssh". Ask for the
escalation with a short reason such as "move-session needs ssh to the target machine".

## 1. Work out the target
The machines and their aliases are the `[machines.*]` tables of `~/.config/agent-machines/machines.toml`
(`references/config.md`). `pi`, `devbox` and `mac` below are examples. If the user's words don't clearly
name one, for example "my other box", ask which machine they mean. Don't guess: moving to the wrong machine stops this
session for nothing.

If the plan says `no machines configured`, help the user write that file first.

## 2. Plan (changes nothing)
```
<skill-dir>/scripts/move-session plan <target>
```
This runs every check and a dry run of the copy (claude-move for Claude Code, rsync for Codex), then prints:
- PASS/WARN/FAIL lines;
- the route;
- which folder is synced and where it lands;
- the git state;
- where `claude --resume` or `codex resume` will start.

Show the user a short summary:
- target machine and target folder;
- what gets copied: the repo (with N changed or untracked files), exactly the session folder, or the transcript only;
- every WARN line.

Things to point out when they appear:
- **"target folder free: … already has files; using …-mv-<id>"**: another copy of the project exists on the target,
  and a live session may be working in it. The default is a fresh `-mv-<id>` folder, so nothing gets overwritten. Tell
  the user both things: the existing folder is left untouched, and you can sync into it instead if they ask. In that
  case add `--into-existing` to the plan and go commands. Never add it on your own.
- **"[worktree]"**: the target already has this repo. The session arrives in a new git worktree of it, with this
  branch's commits and all uncommitted files. If the branch is in use there, it gets a new branch `<branch>-mv-<id>`.
- **"[clone]"**: this session runs in a linked git worktree and the target lacks the repo. It arrives as a new clone
  with this branch's commits only, not the other branches. In both cases staged changes arrive unstaged.
- **"no running helpers"** FAIL: agents this session started would end with it. Wait for them or close them first.
- **"[shared]"**: the folder is on the shared storage (`~/shared`) that every machine sees. Nothing is copied; only
  paths are mapped.
- **"transcript only"**: the session folder is `$HOME`, `/` or `/tmp`, so no files are synced.
- **FAIL on ssh or a missing tool**: stop and report the fix. Nothing has changed. If ssh is the only problem, offer
  `--transcript-only`, which moves the conversation over hc but **not the files**. Say that plainly.

## 3. Confirm
Ask the user to confirm the move. A yes to the plan you showed is enough, and they don't need to repeat the details.
Ask even when they said "move it" before, because the plan may have shown something unexpected, such as a renamed
target folder or a version mismatch. If they decline, you're done, and nothing has changed.

## 4. Go
```
<skill-dir>/scripts/move-session go <target> [--into-existing] [--transcript-only]
```
Use the same flags as the plan the user confirmed. The command:
1. runs the checks again;
2. starts a detached worker;
3. prints `MOVE STARTED. Log: <path>`;
4. returns at once.

The worker waits until this session is idle, copies everything, resumes the session on the target and confirms it is
ready there. Only then does it stop this one.

**End your turn right after this command.** Reply with one short line that gives the target, the target folder and
the log path. Copy the path exactly as printed; it is on the source machine. For example:
"Moving to devbox (/Users/you/projects/foo); this session stops in a moment. Log on pi: ~/.cache/move-session/move-1a2b3c4d.log".
Run no more tools. The worker is waiting for this turn to end, and anything you write after the move starts is not in
the copy that resumes.

If `go` prints `NOT MOVED`, show the failing checks. The session keeps running here.

## What happens next (for your answer if the user asks)
- The resumed session on the target gets a first message from move-session, and it checks `pwd` / `git status` there.
- If anything fails before the copy is confirmed, or the user types here meanwhile, the worker closes the copy and
  this session simply stays. Files already copied stay on the target.
- `move-session status` on the source machine shows the log and the result.
- Details and edge cases are in `references/troubleshooting.md`. Read it when a move failed or the user asks how it
  works. `references/contract.md` describes `--terminal` and `--json`, for programs such as the Herdr sidebar.
