# agent-skills: skills for Herdr

**These skills are made for [Herdr](https://herdr.dev).** They let Claude Code and Codex agents that run in Herdr work
across several machines: move a running session, start an agent somewhere else, wake a sleeping Mac, use its browser, and
keep the skills themselves in repair.

> **You need Herdr first.** move-session, remote-session, device-chooser and mac-browser do not work without it: they start,
> move and read terminals through `hc`, the command of Herdr's core. wake-host and own-skill-feedback also run without
> Herdr.

I run agents in Herdr on a Mac, a Linux VM and a Raspberry Pi, and I built these skills for that setup. To use them on
yours, describe your own machines in one small file first ([Setup](#setup)).

| Skill | What it does | You say, for example |
|---|---|---|
| [move-session](#move-session) | Moves the running session to another machine, with the conversation and every uncommitted file | "move this session to devbox" |
| [remote-session](#remote-session) | Starts an agent on another machine, talks to it, brings its report back | "run the tests on the pi in a separate agent" |
| [device-chooser](#device-chooser) | Decides which machine takes the next agents, from load, tools and your rules, and remembers your answers | "run these evals wherever there is room" |
| [wake-host](#wake-host) | Checks whether a machine sleeps and wakes it with Wake-on-LAN | "is my mac awake? wake it" |
| [mac-browser](#mac-browser) | Uses the logged-in browser on your Mac from a machine that has none | "check the board in my browser" |
| [own-skill-feedback](#own-skill-feedback) | Files a GitHub issue when a skill fails, then asks: fix now or later? | "log this as a skill bug" |

Looking for **FilamentMate**, the skill that takes a 3D model to a finished print? It exists too, in a repo of its own: see
[FilamentMate](#filamentmate).

**On this page:** [How they work together](#how-they-work-together) · [What you need](#what-you-need) ·
[Install](#install) · [Setup](#setup) · [The skills](#the-skills) · [FilamentMate](#filamentmate) ·
[Safety](#safety) · [Tests](#tests) · [Development](#development)

## How they work together

Each skill works alone. Together they cover a normal day with more than one machine:

1. A session on the laptop has become a long job. **"Move this session to devbox."** The laptop can sleep now.
2. On devbox the agent needs the tests run on arm64. It **starts a helper on the pi**, keeps working, and gets the report
   as a message.
3. Twelve eval runs are left, and devbox is busy. It **looks at the load of all three machines**, starts what fits on each,
   and asks before it puts heavy work on the laptop.
4. Then it needs a page behind a login. The browser is on the Mac, and the Mac is asleep. It **wakes the Mac**, **runs one
   browser job there** and gets JSON back.
5. One of the skills got something wrong on the way. At the end of the turn the agent **files an issue** and asks whether to
   fix it now.

The examples below use three made-up machines: `mac` (a laptop that sleeps), `devbox` (a Linux server) and `pi` (a
Raspberry Pi at home).

## What you need

| | move-session | remote-session | device-chooser | wake-host | mac-browser | own-skill-feedback |
|---|---|---|---|---|---|---|
| **Herdr** (`hc`), on both machines and linked | **yes** | **yes** | **yes** | only for `hc:` probes and relays | **yes** | no |
| Python 3.11+ | yes | yes | yes, on all machines | yes | yes | yes |
| `ssh` between the machines | yes, and `rsync` | no | no | for a relay or the wake hook | no | no |
| Other | the agent installed and logged in on the target | the agent installed and logged in there | remote-session, to start the agents | a machine on the sleeper's LAN | a Mac with Chrome or Brave and Claude in Chrome | `gh`, logged in |

`hc` is the command of [Herdr](https://herdr.dev)'s core: it keeps terminals alive and lets machines reach each other's.
`hc machine ls` shows the linked machines and `hc machine add` links one. My own Herdr setup is in
[herdr-config](https://github.com/sadex11/herdr-config).

Everything runs on macOS and Linux. Windows is not supported.

## Install

Install [Herdr](https://herdr.dev) on each machine and link them first (see [What you need](#what-you-need)).

**Claude Code**

```sh
claude plugin marketplace add sadex11/agent-skills
claude plugin install move-session@sadex11 -s user
# the others the same way: remote-session, device-chooser, wake-host, mac-browser, own-skill-feedback
# update later:
claude plugin marketplace update sadex11 && claude plugin update move-session@sadex11
```

**Codex** (CLI 0.177+)

```sh
codex plugin marketplace add sadex11/agent-skills
codex plugin add move-session@sadex11
# update later:
codex plugin marketplace upgrade sadex11
```

In Codex the scripts need escalated permissions, because they use the network. The skills tell the agent so.

**Any agent that [skills.sh](https://skills.sh) supports** (Node 22.20+)

```sh
npx skills add sadex11/agent-skills --list
npx skills add sadex11/agent-skills --skill move-session -g -a claude-code   # Codex: -a codex
```

**Without an installer.** Each skill is a plain Agent Skills folder:

```sh
git clone https://github.com/sadex11/agent-skills ~/src/agent-skills
ln -s ~/src/agent-skills/plugins/move-session/skills/move-session ~/.claude/skills/move-session
# Codex and others: ~/.agents/skills/move-session
```

Install a skill one way only, or the agent has two copies of it. Install it on every machine where you want to give the
order; the target machine does not need it.

## Setup

move-session, remote-session, device-chooser, wake-host and mac-browser read one file,
`~/.config/agent-machines/machines.toml`. No machine is built in, so write it first, and put the same file on every machine:

```toml
[machines.devbox]
hostnames = ["devbox-host"]           # what `hostname` prints there
aliases = ["vm", "server"]            # other words you use for it
workdir = "~/projects"                # where new agents start

[machines.pi]
hostnames = ["raspi"]
aliases = ["raspberry", "rpi"]
workdir = "~/projects"

[machines.mac]
hostnames = ["macbook", "macbook.local"]
aliases = ["laptop", "macbook"]
workdir = "~/projects"
wake = "mac"                          # it sleeps: see [wake.mac]
choose = { heavy = "ask", max_heavy = 2 }   # only for device-chooser

[wake.mac]                            # only for wake-host
mac = "aa:bb:cc:dd:ee:ff"             # its Wi-Fi MAC address
lan = ["mdns:macbook.local", "neigh"]
probe = ["tcp:macbook.local:22"]
senders = ["pi"]                      # machines on the same LAN

[browser]                             # only for mac-browser
machine = "mac"
app = "Google Chrome"                 # or "Brave Browser"
```

**Add a machine later.** Say "add my new box to my machines: 192.0.2.50, user me", or do it by hand: add a table, then let
device-chooser check it.

```toml
[machines.nas]
address = "192.0.2.50"                # IP address or DNS name; not needed when you have an ssh alias
user = "me"
hostnames = ["nas"]
workdir = "~/projects"
```

```sh
device-chooser setup nas              # changes nothing, lists what is missing
device-chooser setup nas --link       # links it in hc, and installs hc there if needed
device-chooser setup --copy-config    # puts the file on the other machines, keeps theirs as .bak
```

Without `address`, the table's name (`devbox`) must be the machine's name in `hc` and its `ssh` alias; if they differ, set `hc = "…"` and
`ssh = "…"`. Every setting is in the [config reference](plugins/remote-session/skills/remote-session/references/config.md).
The file holds a MAC address and names from your network: keep it out of any repo and `chmod 600` it.

To check it, ask your agent "which machines can you start a session on?". remote-session answers with something like:

```text
devbox     connected              aliases: vm, server
mac        this machine           aliases: laptop, macbook (can sleep: wake-host)
pi         connected              aliases: raspberry, rpi
```

own-skill-feedback has [its own small file](#own-skill-feedback).

## The skills

### move-session

Moves the session you are in to another machine and stops it here. The conversation, the repo with its uncommitted and
untracked files, and the project's memory arrive on the other side, and the agent continues there.

**Use it when**
- You leave the desk while an agent is in the middle of something: "I'm heading out, move this session to devbox. I have
  uncommitted changes, make sure they come along."
- The build is too slow here: "relocate this session to devbox and continue there".
- You want to move it from outside: in my [Herdr sidebar](https://github.com/sadex11/herdr-config#move-a-session) I
  right-click a session and pick a machine. The sidebar calls the same script through its
  [JSON interface](plugins/move-session/skills/move-session/references/contract.md).

**What happens**
1. The agent runs a plan that changes nothing. It shows what would be copied, where it lands and every warning, such as a
   different Claude Code version on the target.
2. It asks you to confirm.
3. A background worker waits until the session is idle, copies everything and resumes the session on the target.
4. Only when the copy is confirmed there does it stop the original. If anything fails before that, the original keeps
   running.

If the target already has that folder, nothing in it is overwritten: the session arrives in a fresh git worktree or in a
folder named `<project>-mv-<id>`. `node_modules`, `.venv` and the like are left out.

**Limits:** submodules and a few other cases are listed in
[how it works, and troubleshooting](plugins/move-session/skills/move-session/references/troubleshooting.md). The copying is
done by [claude-move](https://github.com/legifx/claude-move) (MIT), which is included.

### remote-session

Starts a new agent on another machine with a task, while this session stays where it is. The new agent runs in a normal `hc`
terminal, so you can open it, watch it and type into it. Its report comes back to the session that started it.

**Use it when**
- Tests must run on another architecture: "run the full test suite on the pi in a separate agent so we can keep working here".
- A question can be answered on the side: "start a researcher on devbox to find out why the nightly backup is slow".
- You want a second opinion: "spin up a codex on devbox to review this branch".
- You want to steer a browser job yourself: "start a claude with Claude in Chrome on my mac, open the design app and wait
  for my comments".

**What the agent runs**

```sh
remote-session start pi "Run the test suite in ~/projects/app. Report failures. Do not push." --name tests
# STARTED pi/t9 (tests on pi, /home/you/projects)
remote-session wait pi/t9            # until it stops working
remote-session send pi/t9 "also check the arm64 wheels"
remote-session close pi/t9
```

`--agent codex`, `--model` and `--cwd` choose the agent, its model and folder. `--template researcher` uses one of your `hc`
templates; mine are in [herdr-config](https://github.com/sadex11/herdr-config).

**Limits:** Claude Code stops at its trust question in a folder it has never been opened in, so start agents in a known one.

### device-chooser

Decides on which of your machines new agents should run, then starts them there. This session stays the coordinator: it
hands out the work, gets the reports as messages and closes the agents at the end.

**Use it when**
- There are more jobs than this machine can take: "I have 12 eval runs and devbox is busy, use my other machines too".
- A job needs something that is missing here: "I need an agent with a browser, sort out where it should run".
- You just want to know: "which of my machines is free?"

**What the agent runs**

```sh
device-chooser probe
# devbox*      linux/x86_64  load 7.3/4 cores   cpu 75%  mem 4.1/7.8 GB free    working agents 4  room: 1 light, 0 normal, 0 heavy
# mac          darwin/arm64  load 2.1/14 cores  cpu 11%  mem 13.0/24.0 GB free  working agents 1  room: 24 light, 12 normal, 5 heavy
# pi           linux/arm64   load 0.0/4 cores   cpu 0%   mem 2.8/3.7 GB free    working agents 0  room: 4 light, 2 normal, 1 heavy
device-chooser choose --weight heavy --kind evals --jobs 4 --repo ~/projects/app
```

`choose` starts nothing. It prints a verdict as JSON: `go` with the start command for each machine, `ask` with a question for
you, `wake` when the only fitting machine sleeps, or `wait`.

**How it decides**
1. It asks every machine at once for load, memory, tools, power and the project folder. This takes about two seconds and
   installs nothing there.
2. Machines that cannot do the job are out: no browser, wrong CPU, no such folder, or a folder in which Claude Code would
   stop at its trust question.
3. The job stays here while there is room. Otherwise it goes to a machine with the same commit, then to the one with the
   most room. A batch is spread over all of them, and what does not fit waits.
4. Heavy work on a laptop, or on battery, needs your yes.

**Change the rules per machine** in `machines.toml`. This one says that heavy jobs normally run on the Mac, two at a time,
without a question, and that it has a GPU:

```toml
[machines.mac.choose]
heavy = "yes"        # or "ask", "no"
max_heavy = 2
prefer = 1           # higher goes first while it has room
has = ["gpu"]        # what a job can ask for with --need gpu
```

**It remembers.** When it had to ask, it also asks whether your answer is for this time or for always. "Always" is kept in
`~/.local/state/device-chooser/decisions.jsonl`, for that kind of job only, and your other machines pick it up. If
own-skill-feedback is set up, the case is also recorded there. `device-chooser decisions` lists the answers and
`device-chooser forget <id>` drops one.

**Limits:** room is an estimate from fixed costs per light, normal and heavy job. It does not see the usage limits of your
model account, which all machines may share. It does not copy code: it tells the agent when the other checkout differs.

### wake-host

Tells you whether a machine that sleeps is awake, and wakes it.

**Use it when**
- `ssh` to the Mac hangs: "is the mac asleep? wake it if so".
- Or do not ask at all: when remote-session or mac-browser cannot reach the Mac, they point the agent to this skill.

**What the agent runs**

```sh
wake-host status mac      # only looks, sends no packet
wake-host wake mac        # wakes it, 5 seconds to 2 minutes
```

A Wake-on-LAN packet cannot leave the local network. So a machine at home, such as a Raspberry Pi, sends it, and a machine
elsewhere asks that one through a relay command you configure. A Mac answers a packet with only a short "dark wake"; an
optional hook turns it into a full one. Both are explained under
[Mac side and relay](plugins/wake-host/skills/wake-host/references/config.md#mac-side-and-relay).

**Limits:** a MacBook wakes only on AC power, on Wi-Fi, with the lid open. On battery it stays asleep, and the skill says so
instead of trying again and again.

### mac-browser

Lets an agent on a server or a Raspberry Pi use the browser on your Mac, with your logins, through
[Claude in Chrome](https://claude.com/chrome). It runs one job at a time and returns JSON.

**Use it when**
- A page is behind a login: "check my Kaneo board in the browser and list the open tickets".
- A page is empty without JavaScript, so a plain fetch cannot read it.
- You need a small action with a file at the end: "send this prompt in my design app, click Download and bring me the zip here".

**What the agent runs**

```sh
mac-browser check
mac-browser fetch "Open https://app.example.com/board and list the open tickets with title and status" --site app.example.com
```

```json
{"status": "ok", "data": [{"title": "Fix the login page", "status": "open"}], "sources": ["https://app.example.com/board"], "notes": ""}
```

Jobs only read, unless you asked for an action. Then the agent adds `--act`, which allows typing, clicking and downloading
on the sites it names. Even then the job is told never to buy, share, publish, delete or change settings, and to stop at a
login.

**Limits:** these are instructions to the browsing agent, not a sandbox. Each job is a Claude run on the Mac and takes from
30 seconds to a few minutes. It works with the screen locked, but not while the Mac sleeps.

### own-skill-feedback

Skills go out of date. When one of yours fails or says something wrong, this skill records it as a GitHub issue in your
skills repo, one issue per defect, and asks whether to fix it now or later. "Now" starts an agent that checks the claim,
fixes it with a test and opens a pull request. It never merges.

**Use it when**
- A skill failed: "that skill is broken, log it".
- Or let it start by itself: in Claude Code a hook asks the agent once per skill and session to look back at the skills it used.

**Three it found in this repo**
- `remote-session wait` said "idle" before a new agent had begun its first task.
- `wake-host wake` took a dark wake for a real one, and the Mac fell asleep again 45 seconds later.
- mac-browser could only read, so a job that had to click Download had no way to run. That became `--act`.

**Setup.** It is for your own skills in your own repo. Without this file it does nothing:

```toml
# ~/.config/agent-skills-feedback/config.toml
repo = "you/your-skills"              # where the issues go
checkout = "~/src/your-skills"        # where fixes are made
marketplace = "your-marketplace"      # the Claude Code marketplace whose skills are yours
```

**Limits:** it masks common token formats, this computer's name, IP and email addresses and home folders, and records only
the system (such as `Linux/aarch64`). It does not know the names of your other machines or projects, and an issue says what
went wrong in your session. If the repo is public, so is the issue; point `repo` at a private one to keep them to yourself.
The hook exists only in Claude Code, and only for the plugin install.

Found a problem in one of the skills here? Please [open an issue](https://github.com/sadex11/agent-skills/issues).

## FilamentMate

**FilamentMate exists as a skill too.** It takes a 3D model to a print on your own Prusa printer, with the filament you
already own: it finds and checks the model, scales, turns or cuts it, matches your spools and slices it on your computer. It
asks before it changes a model or touches the printer.

For example: "I found this lamp on Printables. Will it fit on my MINI, and do I have enough white PLA?"

It comes with its own command-line tool, so it lives in its own repo,
[sadex11/filamentmate](https://github.com/sadex11/filamentmate), and is not installed from here.

## Safety

These skills act on your machines with your rights. Before you install them, know that:

- move-session copies your files and the whole conversation to the target, and marks the folder as trusted there.
- remote-session and device-chooser start agents that can do what your agent on that machine is allowed to do.
- mac-browser uses the browser where you are logged in.
- Nothing is sent to me. The skills talk to your machines, to your agent's provider and, for feedback, to the GitHub repo you
  set.

## Tests

- About 150 unit tests, with fake `ssh`, `hc` and `gh`, so nothing leaves the computer. They run on every push.
- Eval cases per skill: a real agent gets a request, and graders check what it did. They cost model time, so I run them by
  hand.
- device-chooser, 2026-12-31: 16 eval cases, each passed 2 of 2 runs, and all 23 trigger queries picked the right skill.
- Tests on my real machines. For move-session: tell a session a secret word, move it, ask for the word.

## Development

```text
plugins/<name>/
  .claude-plugin/plugin.json   for Claude Code
  plugin.json                  for Codex, same name and version
  skills/<name>/SKILL.md       the skill, with its scripts/ and references/
  evals/                       eval cases and trigger queries
  tests/                       unit tests with fake tools
```

- `tools/new-plugin.sh <name>` makes a new plugin and adds it to both marketplace files.
- `tools/check.sh` checks the manifests and runs the tests. `tools/check-public.sh` looks for secrets, home folders, private
  addresses and, from a deny file outside the repo, your own host names. Run both before a commit.
- A skill is self-contained: portable frontmatter only, scripts called by paths relative to the skill, no
  `${CLAUDE_PLUGIN_ROOT}`. Skill names are unique across plugins.
- Five skills carry the same `scripts/agent_machines.py` and `references/config.md`. Change all copies together;
  `tools/check.sh` fails when they differ.

Run the evals of one plugin. The results stay outside the repo:

```sh
run=~/evals/move-session/$(date -u +%Y-%m-%dT%H-%M-%SZ); mkdir -p "$run"
claude plugin eval plugins/move-session --runs 2 -j 1 --scaffold --trust-plugin --no-publish \
  --output-dir "$run" --report "$run/report.html" --json "$run/result.json" \
  --allow-tools "Bash(*move-session*)" "Bash(git status:*)" "Bash(git diff:*)" "Bash(pwd)" "Bash(ls:*)" "Bash(echo:*)"
```

Run the move-session evals on Linux: the macOS eval sandbox blocks `ps`, which that skill needs to find its own session.

## License

[MIT](LICENSE). The included claude-move is MIT too, with
[its own licence file](plugins/move-session/skills/move-session/vendor/claude-move/LICENSE).
