---
name: remote-session
description: Start a new Claude Code, Codex or hc-template agent in a Herdr/hc terminal on another of the user's machines (for example a server, a Raspberry Pi or a Mac) with a task, then talk to it, wait for it, read its screen and close it. Its report comes back to this session as an <hc> message. Use it when the user wants work done on a different machine while this session stays here, e.g. "run the tests on the pi in a separate agent", "start a researcher on devbox to look into X", "ask a Claude on my mac to do Y and tell me the result", "spin up a codex on the VM". Do not use it to move this session (that is move-session), to run one quick command (use `hc exec --on <machine>` or ssh), or to wake a sleeping machine (that is wake-host).
license: MIT
compatibility: Claude Code or Codex on Linux/macOS with hc (Herdr core) linked to the target machines, python3 3.11+.
---

# remote-session

Starts an agent on another machine in an hc terminal, so the user can watch it in Herdr, and lets you talk to it.
Everything runs through `scripts/remote-session` next to this file; call it by its absolute path (this skill's
directory plus `/scripts/remote-session`). In Codex, run it with escalated permissions (it talks to the hc server).

## 1. Pick the machine
```
<skill-dir>/scripts/remote-session machines
```
lists the configured machines, marks this one, and shows whether hc can reach each. Each has its own aliases,
such as "laptop" or "rpi". If the user's words don't clearly name a machine, ask. If it is this machine,
say so: a local helper is fine, but check that is what they want. When the user leaves the machine open ("wherever there
is room", "spread them out"), the device-chooser skill picks it from the current load.

## 2. Start
```
<skill-dir>/scripts/remote-session start <machine> "<task>" [--agent claude|codex] [--model M]
    [--template researcher|implementer|reviewer|reviewer-opus] [--cwd DIR] [--name NAME]
    [--agent-arg=FLAG] [--outlive-parent]
```
- Write a task the agent can do alone: goal, folder, what "done" means, what it must not do (push, merge, delete).
- `--template` uses an hc template (`hc templates`); templates already tell the agent its rules and how to report.
  Without one, the script starts the agent CLI (default `claude`) and appends a short footer telling it to report to
  you with `hc send <your address>` and then stay idle.
- `--agent-arg=FLAG` (repeatable) passes one extra argument to the agent CLI. Write it with `=`: `--agent-arg --chrome`
  is refused. It has no effect with `--template`.
- For a Claude with Claude in Chrome on the Mac, add `--agent-arg=--chrome`. Use it for browser work the mac-browser
  skill does not cover, such as a longer job that you or the user steer. Say in the task which sites it may use and
  which actions it may take. For one-shot browser jobs use mac-browser.
- `--cwd` defaults to the machine's `workdir` (`~/projects`). The agent must be allowed to work in that folder; a
  folder Claude Code was never opened in stops at the trust question, so prefer a known project folder.
- Name it after its job (`tests-fts4`, `research-wol`); 1-32 of a-z 0-9 - _. The script prints
  `STARTED <address>`, such as `pi/t4v`. **Use that address in every later command**: a name only resolves on its
  own machine.
- The started agent ends when this session ends (hc closes children with their parent). Add `--outlive-parent` when it
  must go on without you, and tell the user its address, because nobody else will close it.
- Heavy work on the Mac needs the user's yes first.

Exit code 3, `NOT STARTED: … not reachable`: the machine is asleep or offline. If the message says it can sleep, use
the wake-host skill to wake it, then start again. Otherwise tell the user; do not retry in a loop.

## 3. Talk and wait
```
<skill-dir>/scripts/remote-session wait <address> [--timeout 600]   # until it stops working
<skill-dir>/scripts/remote-session send <address> "<text>" [--wait]  # follow-up or answer to its question
<skill-dir>/scripts/remote-session read <address> [--lines 200]      # its screen and history
```
Right after `start`, `wait` lasts until the first turn ends (or the agent blocks). `"ended":false` means the timeout
came first: it is still starting or working, so wait again or `read` its screen.

Its report arrives in this session as `<hc from="…">…</hc>`. Read the actual result (the file it names, or `read`)
before you summarise it to the user. One wait per tool call; never sleep or poll.

## 4. Close
```
<skill-dir>/scripts/remote-session close <address>
<skill-dir>/scripts/remote-session ls        # what you started from this terminal
```
Close every agent you started once you have its result, and before this session ends. Never close a terminal you did
not start.

## Configuration
Machines, aliases, default folders and agent CLIs come from `~/.config/agent-machines/machines.toml` (shared with the
move-session, wake-host and mac-browser skills). No machine is built in. Details and an example:
`references/config.md`. A machine must also be linked in hc on this machine (`hc machine ls`; add one with
`hc machine add`).
