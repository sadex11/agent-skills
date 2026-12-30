#!/usr/bin/env python3
"""wake-host: check whether a machine that sleeps (the Mac) is awake, and wake it with Wake-on-LAN.

Commands:
  status <machine>   probe only: is it awake? Never sends a packet, so it never wakes anything.
  wake <machine>     probe first; if asleep, wake it: send magic packets when this machine is a LAN sender,
                     else run the relay command configured for this machine. Then wait until it answers.
  config [<machine>] print the wake settings in use (the MAC address shortened)

Exit codes: 0 awake, 1 did not come up, 2 usage or config error, 4 no way to wake it from this machine.
Settings: [wake.<key>] in ~/.config/agent-machines/machines.toml (see references/config.md).
Python 3.11+, standard library only. Test mode: WAKE_HOST_SHIMS=<dir> puts fake ssh/hc first on PATH,
WAKE_HOST_NO_SEND=1 never opens a socket for magic packets (prints them instead).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_machines as am  # noqa: E402

_SHIMS = os.environ.get("WAKE_HOST_SHIMS") or os.environ.get("EVAL_WAKE_HOST_SHIMS")
if _SHIMS:
    os.environ["PATH"] = os.path.abspath(_SHIMS) + os.pathsep + os.environ.get("PATH", "")
NO_SEND = "1" in (os.environ.get("WAKE_HOST_NO_SEND"), os.environ.get("EVAL_WAKE_HOST_NO_SEND"))

EXIT_DOWN, EXIT_USAGE, EXIT_NO_ROUTE = 1, 2, 4

WAKE_DEFAULTS = {
    "mac": "",
    "broadcast": ["255.255.255.255"],
    "ports": [9, 7],
    "lan": [],                 # how a LAN sender finds the target's IP: "mdns:<name>", "neigh", "ip:<addr>"
    "probe": [],               # how anyone checks it is up: "hc:<machine>", "tcp:<host>:<port>"
    "probe_timeout_s": 3,
    "rounds": 3,
    "round_wait_s": 20,
    "poll_s": 2,
    "settle_s": 90,            # after a relay: how long to wait for the probes to answer
    "senders": [],             # machine keys on the target's LAN that send packets themselves
    "relay": {},               # machine key (or "*") -> argv run instead of sending; "{verb}" is replaced
    "hook": {},                # optional full-wake ssh hook run by a sender: user, key, host_key_alias, verb, timeout_s
    "state_dir": "~/.local/state/wake-host",
}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def run(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError as e:
        return 127, str(e)
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"


# ---------------------------------------------------------------- config
def wake_settings(cfg: dict, key: str) -> dict:
    name = cfg["machines"][key].get("wake")
    if not name:
        raise am.ConfigError(f"{key} has no `wake` entry in [machines.{key}]: it is not set up to be woken")
    w = cfg.get("wake", {}).get(name)
    if not isinstance(w, dict):
        raise am.ConfigError(f"no [wake.{name}] table in {am.config_path()}; see references/config.md")
    s = {**WAKE_DEFAULTS, **w}
    s["name"] = name
    return s


def normalise_mac(mac: str) -> str:
    hexs = re.sub(r"[^0-9a-fA-F]", "", mac or "")
    if len(hexs) != 12:
        raise am.ConfigError(f"wake.mac must be a 6-byte MAC address, got {mac!r}")
    return ":".join(hexs[i:i + 2] for i in range(0, 12, 2)).lower()


def short_mac(mac: str) -> str:
    return "…:" + mac[-5:] if mac else "(none)"


# ---------------------------------------------------------------- probes
def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(normalise_mac(mac).replace(":", "")) * 16


def tcp_open(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_one(spec: str, timeout: float) -> bool:
    kind, _, rest = spec.partition(":")
    if kind == "tcp":
        host, _, port = rest.rpartition(":")
        return bool(host) and tcp_open(host, int(port or 22), timeout)
    if kind == "hc":
        rc, _ = run(["hc", "exec", "--on", rest, "--timeout", str(int(timeout) + 2), "true"], int(timeout) + 10)
        return rc == 0
    raise am.ConfigError(f"unknown probe {spec!r}: use tcp:<host>:<port> or hc:<machine>")


def awake(s: dict) -> str | None:
    """The first probe that answers, or None."""
    for spec in s["probe"]:
        if probe_one(spec, float(s["probe_timeout_s"])):
            return spec
    return None


def lan_candidates(s: dict, state: Path) -> list[str]:
    ips: list[str] = []
    mac = normalise_mac(s["mac"]) if s["mac"] else ""
    for spec in s["lan"]:
        kind, _, rest = spec.partition(":")
        if kind == "mdns":
            try:
                ips.append(socket.gethostbyname(rest))
            except OSError:
                pass
        elif kind == "neigh" and mac:
            rc, out = run(["ip", "neigh", "show"], 5)
            if rc != 0:
                rc, out = run(["arp", "-an"], 5)
            for line in out.splitlines():
                if mac in line.lower().replace("-", ":"):
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                    if m:
                        ips.append(m.group(1))
        elif kind == "ip":
            ips.append(rest)
    last = state / f"{s['name']}.last-ip"
    if last.is_file():
        ips.append(last.read_text().strip())
    return list(dict.fromkeys(i for i in ips if i))


def lan_up(s: dict, state: Path) -> str | None:
    for ip in lan_candidates(s, state):
        if tcp_open(ip, 22, 1.5):
            (state / f"{s['name']}.last-ip").write_text(ip)
            return ip
    return None


# ---------------------------------------------------------------- wake paths
def send_packets(s: dict) -> None:
    pkt = magic_packet(s["mac"])
    if NO_SEND:
        log(f"(test) would send {len(pkt)}-byte packet for {short_mac(normalise_mac(s['mac']))} to "
            f"{s['broadcast']} ports {s['ports']}")
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        for dst in s["broadcast"]:
            for port in s["ports"]:
                sock.sendto(pkt, (dst, int(port)))
    finally:
        sock.close()


def run_hook(s: dict, ip: str) -> tuple[int, str]:
    h = s["hook"]
    if not h:
        return 0, "no hook configured"
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new"]
    if h.get("key"):
        cmd += ["-i", os.path.expanduser(h["key"]), "-o", "IdentitiesOnly=yes"]
    if h.get("host_key_alias"):
        cmd += ["-o", f"HostKeyAlias={h['host_key_alias']}"]
    target = f"{h['user']}@{ip}" if h.get("user") else ip
    return run(cmd + [target, h.get("verb", "wake")], int(h.get("timeout_s", 60)))


def wake_from_lan(s: dict) -> int:
    if not s["mac"]:
        raise am.ConfigError(f"[wake.{s['name']}] has no `mac`")
    state = Path(os.path.expanduser(s["state_dir"]))
    state.mkdir(parents=True, exist_ok=True)
    lock = open(state / f"{s['name']}.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # one sender at a time; released when the process ends
    t0 = time.time()
    ip = lan_up(s, state) if s["lan"] else None
    for rnd in range(1, int(s["rounds"]) + 1):
        if ip:
            break
        send_packets(s)
        log(f"magic packet round {rnd}/{s['rounds']}")
        end = time.time() + float(s["round_wait_s"])
        while time.time() < end:
            time.sleep(float(s["poll_s"]))
            ip = lan_up(s, state) if s["lan"] else None
            if ip or (not s["lan"] and awake(s)):
                ip = ip or "(probe)"
                break
    if not ip:
        log("FAIL: no answer after the magic packets (on battery? lid closed? Wi-Fi off?)")
        return EXIT_DOWN
    log(f"answers at {ip} after {int(time.time() - t0)} s")
    if s["hook"] and ip != "(probe)":
        rc, out = run_hook(s, ip)
        log(f"full-wake hook rc={rc}: {out[:300]}")
        if rc != 0:
            return EXIT_DOWN
    return 0


def relay_argv(s: dict, me: str | None) -> list[str] | None:
    relay = s["relay"] or {}
    argv = relay.get(me or "") or relay.get("*")
    if not argv:
        return None
    if isinstance(argv, str):
        argv = argv.split()
    return [a.replace("{verb}", "wake") for a in argv]


def wait_awake(s: dict, seconds: float) -> str | None:
    end = time.time() + seconds
    while True:
        hit = awake(s)
        if hit or time.time() >= end:
            return hit
        time.sleep(float(s["poll_s"]))


# ---------------------------------------------------------------- commands
def cmd_status(cfg: dict, key: str, me: str | None) -> int:
    if key == me:
        print(f"{key}: this machine (awake)")
        return 0
    s = wake_settings(cfg, key)
    if not s["probe"]:
        raise am.ConfigError(f"[wake.{s['name']}] has no `probe` list")
    hit = awake(s)
    print(f"{key}: {'AWAKE (' + hit + ')' if hit else 'NOT ANSWERING (asleep or offline)'}")
    return 0 if hit else EXIT_DOWN


def cmd_wake(cfg: dict, key: str, me: str | None) -> int:
    if key == me:
        print(f"{key}: this machine (awake)")
        return 0
    s = wake_settings(cfg, key)
    hit = awake(s) if s["probe"] else None
    # An open port does not prove a full wake: a LAN probe can itself start a ~45 s dark wake, after which the machine
    # sleeps again. With a full-wake hook and a route from here, go on and let the hook make sure.
    if hit and not (s["hook"] and (me in s["senders"] or relay_argv(s, me))):
        print(f"{key}: already AWAKE ({hit}); nothing sent")
        return 0
    seen = f"answers ({hit}), maybe only in a dark wake; making sure" if hit else "not answering"
    if me in s["senders"]:
        log(f"{key} {seen}; waking it from {me}")
        rc = wake_from_lan(s)
        if rc != 0:
            return rc
    else:
        argv = relay_argv(s, me)
        if not argv:
            print(f"NO ROUTE: {me or 'this machine'} is not a LAN sender for {key} and has no relay in "
                  f"[wake.{s['name']}.relay]. Senders: {', '.join(s['senders']) or 'none'}.", file=sys.stderr)
            return EXIT_NO_ROUTE
        log(f"{key} {seen}; relaying: {' '.join(argv)}")
        rc, out = run(argv, int(s["rounds"]) * int(s["round_wait_s"]) + 120)
        for line in out.splitlines()[-6:]:
            log(f"  relay: {line}")
        if rc != 0:
            log(f"relay exit {rc}")
    if s["probe"]:
        hit = wait_awake(s, float(s["settle_s"]))
        if hit and rc != 0:
            print(f"{key}: answers ({hit}), but the relay failed (exit {rc}): this may be a dark wake that ends within a "
                  "minute", file=sys.stderr)
            return EXIT_DOWN
        if hit:
            print(f"{key}: AWAKE ({hit})")
            return 0
        print(f"{key}: still NOT ANSWERING after {s['settle_s']} s", file=sys.stderr)
        return EXIT_DOWN
    return 0 if rc == 0 else EXIT_DOWN


def cmd_config(cfg: dict, key: str | None, me: str | None) -> int:
    keys = [key] if key else [k for k, m in cfg["machines"].items() if m.get("wake")]
    out = {"config": str(am.config_path()), "this_machine": me, "targets": {}}
    for k in keys:
        try:
            s = wake_settings(cfg, k)
        except am.ConfigError as e:
            out["targets"][k] = {"error": str(e)}
            continue
        shown = {**s, "mac": short_mac(normalise_mac(s["mac"])) if s["mac"] else "(none)"}
        relay = relay_argv(s, me)
        shown["route_from_here"] = ("this machine" if k == me else "LAN sender" if me in s["senders"]
                                    else ("relay: " + " ".join(relay)) if relay else "none")
        out["targets"][k] = shown
    print(json.dumps(out, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wake-host", description="Check and wake sleeping machines (Wake-on-LAN).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("status", "wake"):
        sub.add_parser(c).add_argument("machine")
    sub.add_parser("config").add_argument("machine", nargs="?")
    args = ap.parse_args(argv)
    try:
        cfg = am.load()
        me = am.self_key(cfg)
        if args.cmd == "config":
            return cmd_config(cfg, am.resolve(args.machine, cfg) if args.machine else None, me)
        key = am.resolve(args.machine, cfg)
        return cmd_status(cfg, key, me) if args.cmd == "status" else cmd_wake(cfg, key, me)
    except am.ConfigError as e:
        print(f"wake-host: {e}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
