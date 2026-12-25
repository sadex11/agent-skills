---
name: wake-host
description: Check whether one of the user's machines that sleeps (usually a Mac) is awake, and wake it with Wake-on-LAN, sent directly from a machine on its LAN or through a relay. Use it when the Mac or another configured machine does not answer, an ssh or hc command to it hangs or times out, the user says "wake my mac", "is the mac awake?", "the laptop is asleep", or another skill (remote-session, mac-browser) reports the machine is not reachable. Do not use it to keep a machine awake, to sleep or shut one down, or for machines that never sleep.
license: MIT
compatibility: Linux/macOS with python3 3.11+. Sending packets needs a machine on the target's LAN; other machines need a relay command (ssh with a forced-command key, or hc).
---

# wake-host

Everything runs through `scripts/wake-host` next to this file; call it by its absolute path (this skill's directory
plus `/scripts/wake-host`; if that path is on a noexec mount, run `python3 <skill-dir>/scripts/wake_host.py`). In
Codex, run it with escalated permissions (it opens sockets and runs ssh).

## Check
```
<skill-dir>/scripts/wake-host status <machine>
```
Probe only (tcp or hc, as configured); it sends no magic packet. Exit 0 awake, 1 not answering. A LAN probe can itself
give a sleeping Mac a short dark wake (about 45 s), so AWAKE here does not prove it stays up: run `wake` before you
start work there.

## Wake
```
<skill-dir>/scripts/wake-host wake <machine>
```
1. Probes first. If it answers and no full-wake hook (or no route from here) is configured, nothing is sent (exit 0).
   With a hook it goes on, because the answer may come from a dark wake; on an awake Mac this only lights the screen.
2. On a LAN sender (such as a Raspberry Pi at home): sends magic packets in up to 3 rounds, waits for the machine on its LAN address, then runs
   the configured full-wake hook over ssh (on the Mac, `caffeinate -u` turns the short dark wake into a full wake).
3. Elsewhere: runs the relay command configured for this machine (such as `ssh pi-wake wake`), then waits up to
   `settle_s` for the probes to answer.

It takes 5 s to 2 minutes. Run it once; don't loop. Then tell the user the result in one line.

| Exit | Meaning | What to say / do |
|---|---|---|
| 0 | awake | carry on (retry what failed) |
| 1 | did not come up | The Mac wakes only on AC power, lid open, on Wi-Fi. Ask the user to check power, or wake it by hand. |
| 2 | config error | show the message; `references/config.md` has the fix |
| 4 | no route from this machine | not a LAN sender and no relay configured here; run it from a sender, or add a relay |

`wake-host config [<machine>]` prints the settings in use and the route from this machine (the MAC shortened).

## Limits to keep in mind
- Wake-on-LAN cannot cross Tailscale or the internet: a packet must come from a machine on the target's LAN.
- The Mac answers it only on AC power (`pmset -c womp 1`); on battery it stays asleep.
- The full-wake hook and the relay key are set up by hand, once: "Mac side and relay" in `references/config.md`. This
  skill only uses them.

## Configuration
`[wake.<name>]` tables in `~/.config/agent-machines/machines.toml` (shared with remote-session and mac-browser): MAC
address, broadcast addresses, LAN lookup, probes, senders, relays and the hook. See `references/config.md`. The MAC
address and LAN details are personal: they belong in that file only, never in the skill.
