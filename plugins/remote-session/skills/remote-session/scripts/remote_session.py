#!/usr/bin/env python3
"""remote-session: start an agent (Claude Code, Codex, an hc template) in an hc terminal on another machine and talk
to it. Everything goes through hc (Herdr core), so it works the same for any agent CLI.

Commands:
  machines                      configured machines, this one marked, and their hc link state
  start <machine> [opts] TASK   start an agent there with TASK as its first prompt; prints its address
  send <address> TEXT [--wait]  type TEXT into it and press Enter
  wait <address> [--timeout N]  wait until it stops working (a new agent: until its first turn ends)
  read <address> [--lines N]    print its screen (and N lines of history)
  close <address>               end it and remove the terminal
  ls                            terminals started from this terminal (yours), finished ones too

Exit codes: 0 ok, 1 hc error, 2 usage or config error, 3 machine not reachable (asleep? use wake-host).
Python 3.11+, standard library only. Test mode: REMOTE_SESSION_SHIMS=<dir> puts fake hc first on PATH.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_machines as am  # noqa: E402

_SHIMS = os.environ.get("REMOTE_SESSION_SHIMS") or os.environ.get("EVAL_REMOTE_SESSION_SHIMS")
if _SHIMS:
    os.environ["PATH"] = os.path.abspath(_SHIMS) + os.pathsep + os.environ.get("PATH", "")

LABEL = "started-by=remote-session"
NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
EXIT_UNREACHABLE = 3
STARTUP_POLL = 1.0  # seconds between looks at a new agent that has not begun its task


def run(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as e:
        return 127, "", str(e)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(cmd)[:200]}"


def hc_json(args: list[str], timeout: int = 60):
    if "--json" not in args:
        args = [args[0], "--json", *args[1:]]
    rc, out, err = run(["hc", *args], timeout)
    try:
        data = json.loads(out) if out.strip() else None
    except ValueError:
        data = None
    return rc, data, (err or out).strip()


def hc_links() -> dict[str, str] | None:
    """hc machine name -> state, from `hc machine ls` on this machine; None when hc does not answer."""
    rc, data, _ = hc_json(["machine", "ls"], 20)
    if rc != 0 or not isinstance(data, dict):
        return None
    return {m.get("name"): m.get("state", "?") for m in data.get("machines", [])}


def reachable(on: str) -> tuple[bool, str, bool]:
    """Whether hc can run a command on that machine right now, why (not), and whether it may only be asleep."""
    if not on:
        return True, "this machine", False
    links = hc_links()
    if links is None:
        return False, "hc on this machine does not answer (`hc server status`)", False
    state = links.get(on)
    if state is None:
        return False, f"hc on this machine does not know {on!r} (add it with `hc machine add`)", False
    rc, _, err = run(["hc", "exec", "--on", on, "--timeout", "15", "true"], 30)
    if rc != 0:
        return False, f"hc link to {on} is {state}, a test command failed: {err[:200] or rc}", True
    return True, state, False


def remote_home(on: str) -> str:
    if not on:
        return str(Path.home())
    rc, out, _ = run(["hc", "exec", "--on", on, "--timeout", "15", "printenv", "HOME"], 30)
    return out.strip() if rc == 0 and out.strip() else ""


def expand_cwd(path: str, home: str) -> str:
    if path == "~":
        return home
    if path.startswith("~/"):
        return f"{home.rstrip('/')}/{path[2:]}" if home else path
    return path


def reply_address(cfg: dict, me: str | None, target_on: str) -> str:
    """How the started agent addresses this terminal with `hc send`."""
    tid = os.environ.get("HC_TERMINAL_ID", "")
    if not tid:
        return ""
    if not target_on:
        return tid
    if not me:
        return ""
    return f"{cfg['machines'][me].get('hc') or me}/{tid}"


def footer(reply: str, me: str | None) -> str:
    if not reply:
        return ("\n\n---\nYou were started by another agent through remote-session. Its address is unknown, so put "
                "your result in your last message; it will read your screen.")
    return ("\n\n---\nYou were started by another agent" + (f" on {me}" if me else "") + " through remote-session. "
            f"When you are done or stuck, report to it with `hc send {reply} \"<result or blocker>\"` (put long "
            "results in a Markdown file and send its path). Then stay idle: it reads the result and closes this "
            "terminal.")


def build_start(args, cfg: dict, me: str | None) -> tuple[list[str], dict]:
    key = am.resolve(args.machine, cfg)
    on = am.hc_target(cfg, key, me)
    mach = cfg["machines"][key]
    prefix = args.template or args.agent or cfg.get("defaults", {}).get("agent", "claude")
    name = args.name or f"{prefix}-{secrets.token_hex(2)}"
    name = name.lower()
    if not NAME_RE.match(name):
        raise am.ConfigError(f"name {name!r}: use 1-32 of a-z 0-9 - _")
    if args.template and args.agent:
        raise am.ConfigError("give --agent or --template, not both")
    cmd = ["hc", "run", "--bg", "--json", "--name", name, "--label", LABEL]
    for lab in args.label or []:
        cmd += ["--label", lab]
    if args.outlive_parent:
        cmd.append("--outlive-parent")
    if on:
        cmd += ["--on", on]
    info = {"machine": key, "on": on or "(this machine)", "name": name}
    return cmd, {"key": key, "on": on, "mach": mach, "info": info}


def cmd_start(args, cfg: dict, me: str | None) -> int:
    try:
        cmd, ctx = build_start(args, cfg, me)
    except am.ConfigError as e:
        print(f"remote-session: {e}", file=sys.stderr)
        return 2
    on = ctx["on"]
    ok, why, maybe_asleep = reachable(on)
    if not ok:
        wake = maybe_asleep and ctx["mach"].get("wake")
        hint = " It may be asleep: wake it with the wake-host skill, then start again." if wake else ""
        print(f"NOT STARTED: {ctx['key']} is not reachable: {why}.{hint}", file=sys.stderr)
        return EXIT_UNREACHABLE
    home = remote_home(on)
    cwd = expand_cwd(args.cwd or ctx["mach"].get("workdir") or "~", home)
    cmd += ["--cwd", cwd]
    task = args.task
    if args.template:
        cmd += [args.template, task]
    else:
        agent = args.agent or cfg.get("defaults", {}).get("agent", "claude")
        spec = cfg["agents"].get(agent)
        if not spec:
            print(f"remote-session: unknown agent {agent!r}; known: {', '.join(sorted(cfg['agents']))}",
                  file=sys.stderr)
            return 2
        argv = list(spec.get("argv") or [agent])
        if args.model:
            argv += [spec.get("model_flag", "--model"), args.model]
        argv += list(args.agent_arg or [])
        if not args.no_footer:
            task += footer(reply_address(cfg, me, on), me)
        cmd += ["--", *argv, task]
    if args.dry_run:
        print(json.dumps({"would_run": cmd, **ctx["info"]}, indent=2))
        return 0
    rc, data, err = hc_json(cmd[1:], 90)
    if rc == 124:
        print(f"UNKNOWN: hc run did not answer in 90 s, so {ctx['info']['name']} may be running on {ctx['key']}. Look with "
              "`hc ls` before you start it again.", file=sys.stderr)
        return 1
    if rc != 0 or not isinstance(data, dict) or not data.get("address"):
        print(f"NOT STARTED: hc run failed ({rc}): {err[:400]}", file=sys.stderr)
        return 1
    out = {**ctx["info"], "address": data["address"], "cwd": data.get("cwd", cwd), "state": data.get("state")}
    print(f"STARTED {out['address']} ({out['name']} on {ctx['key']}, {out['cwd']})")
    print(json.dumps(out))
    return 0


def passthrough(args_list: list[str], timeout: int, quiet: bool = False) -> int:
    rc, out, err = run(["hc", *args_list], timeout)
    if not quiet or rc != 0:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return 0 if rc == 0 else 1


def has_launch_task(address: str) -> bool:
    """True for a terminal that `start` made: those always get a task, so idle before turn 1 is only startup."""
    rc, data, _ = hc_json(["get", address], 30)
    key, value = LABEL.split("=", 1)
    return rc == 0 and isinstance(data, dict) and (data.get("labels") or {}).get(key) == value


def cmd_wait(address: str, timeout: int) -> int:
    """`hc wait`, but idle at turn 0 does not end it for an agent that `start` gave a task.

    hc raises `turn` each time the status leaves `working`, so idle at turn 0 means the agent has not begun yet
    (startup hooks). Blocked, done, error, exit, a message and terminals without a task end the wait as in hc.
    """
    deadline = time.monotonic() + timeout
    ours = None
    while True:
        left = max(1, round(deadline - time.monotonic()))
        rc, out, err = run(["hc", "wait", "--json", "--timeout", str(left), address], left + 30)
        try:
            res = json.loads(out)
        except ValueError:
            res = None
        starting = (rc == 0 and isinstance(res, dict) and res.get("reason") == "status"
                    and res.get("status") == "idle" and res.get("turn") == 0)
        if starting and ours is None:
            ours = has_launch_task(address)
        if not (starting and ours):
            break
        if time.monotonic() + STARTUP_POLL >= deadline:
            out = json.dumps({**res, "ended": False, "reason": "timeout"}) + "\n"
            break
        time.sleep(STARTUP_POLL)
    sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return 0 if rc == 0 else 1


def cmd_machines(cfg: dict, me: str | None, as_json: bool) -> int:
    links = hc_links() or {}
    rows = []
    for key, m in sorted(cfg["machines"].items()):
        on = am.hc_target(cfg, key, me)
        state = "this machine" if not on else links.get(on, "not in hc machine ls")
        rows.append({"machine": key, "hc": m.get("hc"), "aliases": m.get("aliases", []), "state": state,
                     "workdir": m.get("workdir", "~"), "sleeps": bool(m.get("wake"))})
    if as_json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            extra = " (can sleep: wake-host)" if r["sleeps"] else ""
            print(f"{r['machine']:<10} {r['state']:<22} aliases: {', '.join(r['aliases']) or '-'}{extra}")
        print(f"config: {am.config_path()}{'' if am.config_path().is_file() else ' (not present: no machines configured)'}")
    return 0


def cmd_ls() -> int:
    """Terminals whose parent is this terminal (what this agent started), finished ones included."""
    tid = os.environ.get("HC_TERMINAL_ID", "")
    if not tid:
        print("remote-session: not running in an hc terminal, so it cannot tell which terminals are yours",
              file=sys.stderr)
        return 2
    rc, data, err = hc_json(["ls", "--all"], 30)
    if rc != 0:
        print(err, file=sys.stderr)
        return 1
    items = data if isinstance(data, list) else (data or {}).get("terminals", [])
    mine = [t for t in items if t.get("parent") == tid]
    for t in mine:
        print(f"{t.get('address'):<14} {t.get('name') or '-':<24} {t.get('state') or '-':<8} {t.get('cwd') or ''}")
    if not mine:
        print("no terminals started from this one")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="remote-session", description="Start and talk to agents on other machines through hc.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("machines")
    m.add_argument("--json", action="store_true")
    s = sub.add_parser("start")
    s.add_argument("machine")
    s.add_argument("task")
    s.add_argument("--agent", help="agent from [agents.*] (claude, codex, ...)")
    s.add_argument("--template", help="hc template name (hc templates)")
    s.add_argument("--model")
    s.add_argument("--cwd")
    s.add_argument("--name")
    s.add_argument("--label", action="append")
    s.add_argument("--agent-arg", action="append", help="extra argument for the agent CLI, as --agent-arg=--flag (repeatable)")
    s.add_argument("--no-footer", action="store_true", help="do not append the report-back instructions")
    s.add_argument("--outlive-parent", action="store_true",
                   help="keep it running when this session ends (by default it ends too)")
    s.add_argument("--dry-run", action="store_true")
    se = sub.add_parser("send")
    se.add_argument("address")
    se.add_argument("text")
    se.add_argument("--wait", action="store_true")
    se.add_argument("--timeout", type=int, default=600)
    w = sub.add_parser("wait")
    w.add_argument("address")
    w.add_argument("--timeout", type=int, default=600)
    r = sub.add_parser("read")
    r.add_argument("address")
    r.add_argument("--lines", type=int, default=0)
    c = sub.add_parser("close")
    c.add_argument("address")
    sub.add_parser("ls")
    args = ap.parse_args(argv)

    try:
        cfg = am.load()
    except am.ConfigError as e:
        print(f"remote-session: {e}", file=sys.stderr)
        return 2
    me = am.self_key(cfg)

    if args.cmd == "machines":
        return cmd_machines(cfg, me, args.json)
    if args.cmd == "start":
        return cmd_start(args, cfg, me)
    if args.cmd == "send":
        extra = ["--wait", "--timeout", str(args.timeout)] if args.wait else []
        return passthrough(["send", *extra, args.address, args.text], args.timeout + 30 if args.wait else 60)
    if args.cmd == "wait":
        return cmd_wait(args.address, args.timeout)
    if args.cmd == "read":
        return passthrough(["read", "--lines", str(args.lines), args.address], 60)
    if args.cmd == "close":
        rc1 = passthrough(["kill", args.address], 60, quiet=True)
        rc2 = passthrough(["rm", args.address], 60, quiet=True)
        if rc1 == 0 and rc2 == 0:
            print(f"closed {args.address}")
        return 0 if rc2 == 0 else 1
    if args.cmd == "ls":
        return cmd_ls()
    return 2


if __name__ == "__main__":
    sys.exit(main())
