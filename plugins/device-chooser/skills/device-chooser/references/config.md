# Shared machines config (`machines.toml`)

The move-session, remote-session, wake-host, mac-browser and device-chooser skills read one file:
`~/.config/agent-machines/machines.toml`, or the path in `$AGENT_MACHINES_CONFIG`. Put the same file on every machine. It
holds personal data (MAC address, LAN): keep it out of any repo, mode 600.

Python 3.11+ reads it (tomllib). `AGENT_MACHINES_SELF=<key>` forces which machine the scripts think they run on.

## Machines

```toml
[machines.pi]                      # the key is the name the skills print
hc = "pi"                          # name in `hc machine ls` on the other machines (default: the key)
ssh = "pi"                         # ssh alias (default: user@address, else the hc name); move-session copies files over it
hostnames = ["raspi"]              # what `hostname` prints there: how a script finds "this machine"
aliases = ["rpi", "raspberry"]     # other words you may use for it
workdir = "~/projects"             # default folder for agents started there

[machines.mac]
hostnames = ["macbook", "macbook.local"]
aliases = ["laptop", "macbook"]
workdir = "~/projects"
wake = "mac"                       # name of a [wake.*] table, only for machines that sleep

[machines.devbox]
hostnames = ["devbox-host"]
aliases = ["vm", "dev"]
workdir = "~/projects"

[machines.nas]                     # no ssh alias needed: give the address and the login name
address = "192.0.2.50"             # IP address or DNS name (another port than 22: make a Host entry in ~/.ssh/config, set ssh)
user = "me"
hostnames = ["nas"]
workdir = "~/projects"
```

No machine is built in. A machine that is not in the file is unknown to the skills: they stop with a clear message. It
must also be linked in hc (`hc machine ls`; add one with `hc machine add`). `pi`, `mac` and `devbox` are the example
names used in all these skills.

### Add a machine

1. Add its `[machines.<key>]` table. Your ssh key must already log in there without a question.
2. Run `device-chooser setup <key>`. It changes nothing and lists what is missing: the hc link, a wrong `hostnames`, the
   folder, the agent, Claude Code's trust question, an old python3, or another config file there.
3. `device-chooser setup <key> --link` links it in hc (and puts hc on it if it has none). `device-chooser setup
   --copy-config` puts this file on all linked machines; a different file there is kept as `machines.toml.bak-<time>`.

hc links go one way: link the machines from the new one too if you want to give orders there.

## Agents (remote-session)

```toml
[defaults]
agent = "claude"                   # used when `start` gets no --agent/--template

[agents.codex]
argv = ["codex"]                   # the command; the task is appended as the last argument
model_flag = "-m"                  # flag that takes --model's value
```

Built in: `claude` (`--model`) and `codex` (`-m`).

## Choosing (device-chooser)

Optional. Which jobs a machine may get without a question, on top of what the probe finds (load, memory, tools):

```toml
[machines.mac.choose]
heavy = "ask"                      # heavy jobs there: "yes", "ask" the user first, or "no"
max_heavy = 2                      # heavy jobs at once, those started by device-chooser (default: cores / 4, at least 1)
max_agents = 6                     # no new job when this many agents are working there (default: no limit)
prefer = 1                         # higher goes first while it has room, even before the machine you ask from (default: 0)
has = ["gpu"]                      # what the probe cannot see; a job asks for it with --need gpu
```

A preferred machine still comes after those with the right checkout, and one that must be asked about (`heavy = "ask"`)
after those that need no question. For "heavy jobs normally run on the mac", set `heavy = "yes"` and `prefer = 1` there.

`heavy` is `"ask"` for a machine with `wake` (somebody's laptop) and `"yes"` for the others unless you set it.

## Wake (wake-host)

```toml
[wake.mac]
mac = "aa:bb:cc:dd:ee:ff"                         # the Wi-Fi MAC (macOS: Private Wi-Fi address set to Fixed)
broadcast = ["192.168.1.255", "255.255.255.255"]  # default ["255.255.255.255"]
ports = [9, 7]
lan = ["mdns:macbook.local", "neigh"]             # LAN sender: find its IP by mDNS, the ARP table, or "ip:<addr>"
probe = ["tcp:macbook.local:22", "tcp:mac:22"]    # awake if any answers; also "hc:<machine>"
probe_timeout_s = 3
senders = ["pi"]                                  # machines on its LAN that send the packets themselves
rounds = 3                                        # packet rounds, each followed by round_wait_s of polling
round_wait_s = 20
settle_s = 90                                     # after a relay: how long to wait for the probes
hook = { user = "you", key = "~/.ssh/id_ed25519_wakemac", host_key_alias = "mac-lan", verb = "wake", timeout_s = 60 }
state_dir = "~/.local/state/wake-host"            # last good LAN IP and the sender lock

[wake.mac.relay]                                  # machines that are not senders: the command to run instead
devbox = ["ssh", "pi-wake", "{verb}"]            # "{verb}" becomes "wake"; "*" = any other machine
```

The hook is the optional ssh command a sender runs once the machine answers on its LAN (on the Mac a forced-command key
runs `caffeinate -u -t 3`, which turns the short dark wake into a full one). Leave `hook` out to skip it.

### Mac side and relay

Both are optional and set up by hand once.

- **Wake for network access** must be on: `sudo pmset -c womp 1`. It works on AC power only.
- **Full-wake hook.** A magic packet gives a Mac a dark wake of about 45 seconds. To turn it into a full one, make an ssh
  key for the sender and add its public half to `~/.ssh/authorized_keys` on the Mac with a forced command, so the key can
  do nothing else: `restrict,command="/usr/bin/caffeinate -u -t 3" ssh-ed25519 AAAA... wake-hook`. Then set `hook`.
- **Relay.** Wake-on-LAN packets do not leave the LAN. A machine elsewhere asks a sender instead: give it an ssh key whose
  forced command on the sender runs `wake-host wake mac`, or use `["hc", "exec", "--on", "pi", ...]`. Then set `relay`.

## Browser (mac-browser)

```toml
[browser]
machine = "mac"                    # where the browser with Claude in Chrome runs
app = "Brave Browser"              # macOS app name, for `open -a` (Google Chrome, Brave Browser, ...)
model = "sonnet"
timeout_s = 600                    # one fetch, end to end
scratch = "~/.cache/mac-browser"   # per-job folders on that machine
allowed_sites = []                 # optional: hostnames the job may visit; empty = whatever the task names
```
