---
name: device-chooser
description: Decide on which of the user's machines (for example a server, a Raspberry Pi and a Mac) new agent sessions, helpers or batch jobs should run, from their current load, memory, tools and the user's rules, then start them there in Herdr/hc terminals while this session coordinates. Use it before starting several agents, evals, test runs or another long or heavy job when more than one machine could take it, when this machine is slow or overloaded, when a job needs something this machine lacks (a browser, docker, another CPU architecture), and when the user says "run it wherever there is room", "spread these over my machines", "use the mac too to speed this up", "which machine is free?", and to add a machine to the config or check its setup. Do not use it when the user already named the machine (remote-session), to move this session (move-session), for quick commands, or to choose a cloud provider or buy hardware.
license: MIT
compatibility: Claude Code or Codex on Linux/macOS with hc (Herdr core) linked to the other machines, python3 3.11+ on all of them, and the remote-session skill to start the agents.
---

# device-chooser

A script looks at all machines and applies fixed rules; you describe the job, act on the verdict and coordinate.
Call `scripts/device-chooser` next to this file by its absolute path. In Codex, run it with escalated permissions (it
talks to the hc server). It takes a few seconds and changes nothing on the machines.

## 1. Describe the job and choose
```
<skill-dir>/scripts/device-chooser choose --weight light|normal|heavy --kind <word> [--jobs N]
    [--need browser|docker|x86_64|arm64|macos|linux|<tool>]... [--repo DIR] [--agent codex]
```
- `--weight`, per job: `light` mostly waits for the model or the network (research, docs, one browser job); `normal`
  edits code and runs a few tests; `heavy` keeps cores busy for minutes (full test suite, builds, eval batches).
- `--kind`: one word that you would use again for the same sort of job: `evals`, `tests`, `build`, `browser`,
  `research`. Remembered answers are found by it.
- `--jobs N`: ask once for all equal jobs. Separate calls in a row do not see each other's jobs in the load yet.
- `--repo DIR`: the folder that the job works in, as its path here (it need not exist here). Machines without it are left
  out, and `notes` warns when their copy differs from the one here. Leave it out only when the job needs no folder.
- Only `--need` what the job really cannot do without.

- For something that the probe cannot see, such as a GPU, use the word from `has` in the config.

To answer "which machine is free?", run `<skill-dir>/scripts/device-chooser probe`.

## 2. Act on `verdict`
**`go`**: for each entry of `assignments`, start `jobs` agents with its `start` command. Fill in `<task>` and a `<name>`
that is unique per job, and keep its labels: they are how later choices count the heavy jobs. You may add options of
`remote-session start`, such as `--model`.
- Read `notes` first. A machine whose checkout differs gives results for the wrong code. Settle that before you start
  (ask before you commit or push; a few changed files can go along with the task, to be used in a scratch folder), or keep
  the job here with `--exclude <machine>`.
- `waiting` jobs found no room. When one of the started jobs ends, close it and choose again for the rest.
- `"here": true` is this machine. Start it the same way, so that the user can watch it in Herdr.
- A one-shot browser job (read a page, one small action) goes through the mac-browser skill instead of `start`.

**`ask`**: put `question` with its `options` to the user, together with what you would do and why. Do not decide it for
them, and do not start anything on a machine that the question is about. Then follow `if_yes`; `--allow <machine>` is
only for a yes the user gave in this conversation. If they say wait, start the `assignments` there are, or nothing.
Then do step 3.
When `options` is empty, no machine can do the job: tell the user the reasons in `question`.

**`wake`**: `machine` is asleep and the job cannot run elsewhere now. If `needs_yes` is true, ask the user first. Wake it
with the wake-host skill and choose again (plus `--allow <machine>` after a yes). If it does not wake, choose again with
`--exclude <machine>`.

**`wait`**: the user decided earlier to wait in this case. Say so, and choose again when a running job ends.

If the verdict looks wrong to you, say why and ask the user. Do not work around it.

## 3. Remember how the user decided
After an `ask` with a `key`, ask in the same breath whether the answer is for this time only or for always. Only for
always:
```
<skill-dir>/scripts/device-chooser remember --key '<key>' --choice <machine>|here|wait \
    --situation "<one line: what was asked, what the user decided and why>"
```
Next time the same kind of job gets that answer without a question. Tell the user when a verdict has `remembered`:
`decisions` lists them and `forget <id>` drops one. The machines pick up each other's answers by themselves.

If the own-skill-feedback skill is installed, also record it there, so that the rules here can improve (it goes to a GitHub
issue: no secrets, no private names):
`record --skill device-chooser --kind decision --signature "<key>" --summary "<situation>" --resolution "<answer and why>"`.

## 4. Coordinate
You are the coordinator: the agents you started report here as `<hc from="…">` messages.
- Give every agent its own part of the work and its own output place. Say where results go; files on another machine are
  not here (`hc file read --on <machine> <path>` fetches one).
- Waiting, follow-ups, reading and closing: the remote-session skill, always with the address that `start` printed.
- When `start` exits with 3 the machine went away: choose again with `--exclude <machine>`.
- Agents end when this session ends. Do not close or move this session while they run.
- At the end: collect the results, close every agent you started, and tell the user what ran where.

## Rules it applies
1. Left out: machines that do not answer, lack a needed tool, browser, architecture or the folder, where Claude Code would
   stop at its trust question, or with less than 3 GB of disk.
2. Room comes from free cores and memory, for 0.5, 1 or 2 cores and GB per light, normal or heavy job. A light job
   starts even where the state is `full` when no machine has room, unless that one is out of memory or at its limit.
3. Machines with the right checkout come first. Among them: the one the user prefers (`prefer`), then this one, then the
   one with the most room.
4. Heavy jobs on a machine that can sleep (a laptop), or that runs on battery, need the user's yes. `heavy`, `max_heavy`,
   `max_agents`, `prefer` and `has` per machine are in `references/config.md`, "Choosing".
5. More machines give more CPU, not more model quota: agents on the same account share its limits.

## Add or check a machine
All machines are described in one file, `~/.config/agent-machines/machines.toml` (or `$AGENT_MACHINES_CONFIG`). To add one:
1. Get its IP address, DNS name or ssh alias, and the login name. Ask for what you do not know; do not guess.
2. Add a table to the file. Every key is in `references/config.md`:
   ```toml
   [machines.nas]
   address = "192.0.2.50"
   user = "me"
   hostnames = ["nas"]        # what `hostname` prints there
   workdir = "~/projects"
   ```
3. Run `<skill-dir>/scripts/device-chooser setup nas`. It changes nothing and lists what is missing. Fix the file where it
   says so.
4. `setup nas --link` links the machine in hc and installs hc there. A request to add the machine covers this.
5. Agents can run there now. To give orders from a machine, it needs the same file: `setup --copy-config` replaces it on
   all of them, `setup nas --copy-config` only there (an old one stays as a `.bak` file). Ask the user first.

A rule such as "heavy jobs may always run on the mac" or "prefer the mac" also belongs in this file (`choose`), not in a
remembered answer.
