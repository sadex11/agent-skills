#!/usr/bin/env python3
"""move-session: move a running Claude Code or Codex session to another machine.

Subcommands (human-readable text; --json for machine output, see references/contract.md):
  preflight <target>                 checks only, changes nothing
  plan <target> [--into-existing]    preflight + dry run: what would be copied where
  go <target> [--into-existing] [--transcript-only] [--when-idle]
                                     start the move in a detached worker and return at once
  status [--job ID]                  the last move's log and result (--json: all recent jobs)
  cancel <job>                       stop a move that has not stopped the original yet

By default it moves the session it runs in; --terminal <hc terminal> moves another one on this machine.

The worker keeps the original running until the copy is confirmed:
wait until idle, copy files + transcript, start the agent's resume command on the target (hc run, no prompt),
confirm it is live, idle and the same session, check that the original got no new work, stop the original,
send the copy a note. Any failure before the stop closes the copy and leaves the original as it was.
- Claude Code: transcript with the vendored claude-move (--keep-running --no-launch), `claude --resume`.
- Codex: the rollout (~/.codex/sessions/...) copied with paths rewritten, `codex resume`. Codex rebuilds its
  sqlite state from the rollout file on first lookup.
- Files: rsync of the folder; or, for a linked git worktree and for a repo the target already has, a git worktree
  there (the commit is pushed over ssh to a private ref) with the uncommitted files copied over it.

Python 3.8+ standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import os
import shlex
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_machines as am  # noqa: E402

SKILL_DIR = HERE.parent
CLAUDE_MOVE = SKILL_DIR / "vendor" / "claude-move" / "bin" / "claude-move"
STATE_DIR = Path(os.environ.get("MOVE_SESSION_STATE_DIR") or Path.home() / ".cache" / "move-session")
# Test/eval mode: never stop, sync or launch. EVAL_* names because `claude plugin eval` only passes EVAL_* env.
DRY = "1" in (os.environ.get("MOVE_SESSION_DRY"), os.environ.get("EVAL_MOVE_SESSION_DRY"))
_SHIMS = os.environ.get("MOVE_SESSION_SHIMS") or os.environ.get("EVAL_MOVE_SESSION_SHIMS")
if _SHIMS:  # fake ssh/hc/rsync first on PATH (tests/shims): nothing leaves the machine
    os.environ["PATH"] = os.path.abspath(_SHIMS) + os.pathsep + os.environ.get("PATH", "")

CONTRACT = 1  # version of the --json output (references/contract.md)
# A session this big or old would open with a "resume from summary?" question; the copy must open as it is.
RESUME_ENV = ["env", "CLAUDE_CODE_RESUME_TOKEN_THRESHOLD=100000000", "CLAUDE_CODE_RESUME_THRESHOLD_MINUTES=100000000"]
PASSTHROUGH_FLAGS_WITH_VALUE = ("--model", "--permission-mode", "--effort", "--agent")
PASSTHROUGH_FLAGS = ("--dangerously-skip-permissions",)
CODEX_FLAGS_WITH_VALUE = ("--model", "-m", "--sandbox", "-s", "--ask-for-approval", "-a", "--profile", "-p", "-c",
                          "--config")
CODEX_FLAGS = ("--dangerously-bypass-approvals-and-sandbox", "--yolo", "--full-auto", "--search")


# ---------------------------------------------------------------- helpers
def run(cmd, timeout=30, input_text=None, env=None):
    """Run a command, never raise; return (rc, stdout, stderr)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text, env=env)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as e:
        return 127, "", str(e)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(map(str, cmd))[:200]}"


def ssh(host, script, timeout=20):
    return run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, script], timeout=timeout)


def load_hosts():
    """The machines of machines.toml (references/config.md), then those of the older hosts.json, which win:
    {"hosts": {name: {"ssh": ..., "hc": ..., "hostnames": [...], "aliases": [...]}}}"""
    hosts = {}
    try:
        hosts.update(am.load()["machines"])
    except am.ConfigError as e:
        print(f"warning: ignoring {e}", file=sys.stderr)
    cfg = Path(os.environ.get("MOVE_SESSION_HOSTS") or Path.home() / ".config" / "move-session" / "hosts.json")
    if cfg.is_file():
        try:
            hosts.update(json.loads(cfg.read_text()).get("hosts") or {})
        except (OSError, ValueError) as e:
            print(f"warning: ignoring {cfg}: {e}", file=sys.stderr)
    return hosts


def resolve_target(spec, hosts):
    """Map what the user said (devbox, mac, pi...) to a host key, or raise ValueError."""
    s = (spec or "").strip().lower()
    if not s:
        raise ValueError("no target machine given")
    for key, h in hosts.items():
        if s == key or s in [a.lower() for a in h.get("aliases", [])] or s in [x.lower() for x in h.get("hostnames", [])]:
            return key
    if not hosts:
        raise ValueError(f"no machines configured: describe yours in {am.config_path()} (see references/config.md)")
    raise ValueError(f"unknown target {spec!r}; known: {', '.join(sorted(hosts))}")


def self_host_key(hosts, hostname=None):
    hn = (hostname or socket.gethostname()).lower()
    short = hn.split(".")[0]
    for key, h in hosts.items():
        names = [x.lower() for x in h.get("hostnames", [])]
        if hn in names or short in names or short == key:
            return key
    return None


def find_session(env=None):
    """Return dict(agent, sid, pid, cwd, status, ...) of the Claude Code or Codex session this process runs in."""
    env = env if env is not None else os.environ
    if env.get("CODEX_THREAD_ID") and not env.get("CLAUDE_CODE_SESSION_ID") and not env.get("CLAUDE_PID"):
        return find_codex_session(env)
    s = find_claude_session(env)
    s["agent"] = "claude"
    return s


def codex_home(env=None):
    env = env if env is not None else os.environ
    return Path(env.get("CODEX_HOME") or Path.home() / ".codex")


def find_codex_rollout(tid, env=None):
    hits = sorted((codex_home(env) / "sessions").glob(f"*/*/*/rollout-*-{tid}.jsonl*"))
    return hits[-1] if hits else None


def find_codex_session(env=None):
    env = env if env is not None else os.environ
    tid = env["CODEX_THREAD_ID"]
    roll = find_codex_rollout(tid, env)
    cwd = os.getcwd()
    if roll and roll.suffix == ".jsonl":
        try:
            with open(roll) as f:
                meta = json.loads(f.readline())
            cwd = (meta.get("payload") or {}).get("cwd") or cwd
        except (OSError, ValueError):
            pass
    pid = None
    cur = os.getppid()
    for _ in range(64):  # the codex process is an ancestor of this shell
        if cur <= 1:
            break
        if _proc_name(cur) == "codex":
            pid = cur
            break
        cur = _ppid(cur) or 1
    _, out, _ = run(["codex", "--version"], timeout=20)
    return {"agent": "codex", "sid": tid, "pid": pid, "cwd": cwd, "status": None, "file": None,
            "rollout": str(roll) if roll else None, "version": out.strip().splitlines()[0] if out.strip() else None}


def _proc_name(pid):
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        rc, out, _ = run(["ps", "-o", "comm=", "-p", str(pid)], timeout=5)
        return os.path.basename(out.strip()) if rc == 0 else None


def find_claude_session(env):
    sessions = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "sessions"
    pid = env.get("CLAUDE_PID")
    candidates = []
    if pid and pid.isdigit():
        candidates.append(int(pid))
    # walk the parent chain as a fallback
    cur = os.getppid()
    for _ in range(64):
        if cur <= 1:
            break
        candidates.append(cur)
        cur = _ppid(cur) or 1
    for p in candidates:
        f = sessions / f"{p}.json"
        if f.is_file():
            try:
                d = json.loads(f.read_text())
            except ValueError:
                continue
            sid = d.get("sessionId")
            if env.get("CLAUDE_CODE_SESSION_ID") and sid != env["CLAUDE_CODE_SESSION_ID"]:
                continue
            return {"sid": sid, "pid": int(d.get("pid") or p), "cwd": d.get("cwd") or os.getcwd(),
                    "status": d.get("status"), "file": str(f), "version": d.get("version")}
    sid = env.get("CLAUDE_CODE_SESSION_ID")
    if sid:
        return {"sid": sid, "pid": int(pid) if pid and pid.isdigit() else None, "cwd": os.getcwd(),
                "status": None, "file": None}
    raise LookupError("not running inside a Claude Code or Codex session "
                      "(no CLAUDE_PID / ~/.claude/sessions entry, no CODEX_THREAD_ID)")


def process_tree(root):
    """[root, its descendants...] in breadth-first order."""
    rc, out, _ = run(["ps", "-axo", "pid=,ppid="], timeout=10)
    kids = {}
    for ln in out.splitlines() if rc == 0 else []:
        a = ln.split()
        if len(a) == 2:
            kids.setdefault(int(a[1]), []).append(int(a[0]))
    todo, seen = [root], []
    while todo:
        p = todo.pop(0)
        if p not in seen:
            seen.append(p)
            todo += kids.get(p, [])
    return seen


def open_rollout(pid):
    """The rollout file a codex process has open, or None."""
    fds = Path(f"/proc/{pid}/fd")
    names = []
    if fds.is_dir():
        for f in fds.iterdir():
            try:
                names.append(os.readlink(f))
            except OSError:
                pass
    else:
        _, out, _ = run(["lsof", "-p", str(pid), "-Fn"], timeout=15)
        names = [ln[1:] for ln in out.splitlines() if ln.startswith("n")]
    return next((n for n in names if re.search(r"/rollout-[^/]*\.jsonl$", n)), None)


def find_terminal_session(term, claude_dir=None):
    """The session running in an hc terminal of this machine (the dict hc_terminal returns)."""
    if not term or not term.get("pid"):
        raise LookupError("no live terminal of that name on this machine")
    pids = list(dict.fromkeys([p for p in (term.get("fg_pid"),) if p] + process_tree(term["pid"])))
    sessions = Path(claude_dir or Path.home() / ".claude") / "sessions"
    for p in pids:
        f = sessions / f"{p}.json"
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        return {"agent": "claude", "sid": d["sessionId"], "pid": p, "cwd": d.get("cwd"), "status": d.get("status"),
                "file": str(f), "version": d.get("version")}
    for p in pids:
        if _proc_name(p) != "codex":
            continue
        roll = open_rollout(p)
        m = re.search(r"rollout-.*-([0-9a-f]{8}-[0-9a-f-]{27})\.jsonl$", roll or "")
        if not m:
            raise LookupError("this Codex session has no conversation file open yet (send it a first message)")
        s = find_codex_session({"CODEX_THREAD_ID": m.group(1), "CODEX_HOME": roll.split("/sessions/")[0]})
        s.update(pid=p)
        return s
    raise LookupError("no Claude Code or Codex session runs in that terminal")


def _ppid(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat[stat.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        rc, out, _ = run(["ps", "-o", "ppid=", "-p", str(pid)], timeout=5)
        return int(out.strip()) if rc == 0 and out.strip().isdigit() else None


def hc_terminal(env=None, tid=None):
    env = env if env is not None else os.environ
    tid = tid or env.get("HC_TERMINAL_ID")
    if not tid:
        return None
    rc, out, _ = run(["hc", "get", tid, "--json"], timeout=10)
    if rc != 0:
        return {"id": tid}
    try:
        d = json.loads(out)
    except ValueError:
        return {"id": tid}
    fg = d.get("foreground") or {}
    return {"id": d.get("address") or tid, "name": d.get("name"), "keep": bool(d.get("keep")),
            "argv": d.get("argv") or [], "parent": d.get("parent"), "where": (d.get("labels") or {}).get("where"),
            "space": (d.get("labels") or {}).get("herdr.space"), "state": d.get("state"), "pid": d.get("pid"),
            "fg_pid": fg.get("pid"), "fg_argv": fg.get("argv") or [],
            "status": (d.get("status") or {}).get("state") if isinstance(d.get("status"), dict) else d.get("status")}


def live_helpers(term, me_hc=None):
    """Live terminals this one started: [{address, name, ends}] (ends: hc ends it with its starter)."""
    rc, out, _ = run(["hc", "ls", "--json"], timeout=20)
    try:
        d = json.loads(out) if rc == 0 else []
    except ValueError:
        return []
    mine = {term["id"], f"{me_hc}/{term['id']}"}
    found = []
    for t in (d.get("terminals") or []) if isinstance(d, dict) else d:
        if t.get("address") in mine:
            continue
        rc, out, _ = run(["hc", "get", t["address"], "--json"], timeout=15)
        try:
            g = json.loads(out) if rc == 0 else {}
        except ValueError:
            continue
        if g.get("parent") in mine and g.get("state") == "live":
            found.append({"address": t["address"], "name": g.get("name"), "ends": g.get("die_with_parent") is not False})
    return found


def session_state(sess, term=None):
    """idle | busy | waiting (a question or a permission is open) | gone."""
    if sess.get("pid") and not pid_alive(sess["pid"]):
        return "gone"
    if term and term.get("id"):
        now = hc_terminal(tid=term["id"]) or {}
        if now.get("status") == "blocked":
            return "waiting"
    if sess.get("agent") == "codex":
        r = sess.get("rollout")
        try:
            return "idle" if r and codex_turn_done(r) and time.time() - os.path.getmtime(r) > 1.5 else "busy"
        except OSError:
            return "gone"
    try:
        st = json.loads(Path(sess["file"]).read_text()).get("status")
    except (OSError, ValueError, TypeError):
        return "busy"
    return st if st in ("idle", "waiting") else "busy"


def fingerprint(sess, transcript):
    """What changes when the conversation goes on (not when the agent only writes housekeeping lines)."""
    if sess.get("agent") == "codex":
        return str(os.path.getsize(transcript))
    n, last = 0, ""
    with open(transcript, encoding="utf-8", errors="replace") as f:
        for ln in f:
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("type") in ("user", "assistant"):
                n, last = n + 1, o.get("uuid") or ""
    return f"{n}:{last}"


def passthrough_args(argv, agent="claude"):
    """Keep model/permission flags of the original agent command for the resumed one."""
    flags, with_value = ((CODEX_FLAGS, CODEX_FLAGS_WITH_VALUE) if agent == "codex"
                         else (PASSTHROUGH_FLAGS, PASSTHROUGH_FLAGS_WITH_VALUE))
    argv = list(argv or [])
    # flags count only after the agent binary itself (argv may be `env X=1 claude ...` or a shell wrapper)
    start = next((k for k, x in enumerate(argv) if os.path.basename(str(x)) == agent), None)
    if start is None:
        return []
    out, i = [], start + 1
    while i < len(argv):
        a = argv[i]
        if a in flags:
            out.append(a)
        elif a in with_value and i + 1 < len(argv):
            out += [a, argv[i + 1]]
            i += 1
        elif any(a.startswith(f + "=") for f in with_value if f.startswith("--")):
            out.append(a)
        i += 1
    return out


def git_info(path):
    rc, out, _ = run(["git", "-C", path, "rev-parse", "--show-toplevel"], timeout=10)
    if rc != 0:
        return None
    root = out.strip()
    _, st, _ = run(["git", "-C", root, "status", "--porcelain"], timeout=20)
    _, head, _ = run(["git", "-C", root, "rev-parse", "--short", "HEAD"], timeout=10)
    lines = [ln for ln in st.splitlines() if ln.strip()]
    _, dirs, _ = run(["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"], timeout=10)
    gd = dirs.split("\n")
    _, br, _ = run(["git", "-C", root, "symbolic-ref", "-q", "--short", "HEAD"], timeout=10)
    _, first, _ = run(["git", "-C", root, "rev-list", "--max-parents=0", "HEAD"], timeout=30)
    _, url, _ = run(["git", "-C", root, "remote", "get-url", "origin"], timeout=10)
    _, wts, _ = run(["git", "-C", root, "worktree", "list", "--porcelain"], timeout=10)
    common = gd[1].rstrip("/") if len(gd) > 1 else ""
    inner = [os.path.relpath(w[9:], root) for w in wts.splitlines() if w.startswith("worktree ")
             and w[9:].startswith(root.rstrip("/") + "/")]
    return {"linked": bool(common) and os.path.realpath(gd[0]) != os.path.realpath(common),
            "main": os.path.dirname(common) if os.path.basename(common) == ".git" else common,
            "branch": br.strip() or None, "first": (first.split() or [None])[-1], "origin": url.strip() or None,
            "inner": inner, "submodules": os.path.exists(os.path.join(root, ".gitmodules")),
            "root": root, "head": head.strip() or None, "dirty": len([l for l in lines if not l.startswith("??")]),
            "untracked": len([l for l in lines if l.startswith("??")])}


def choose_project(cwd, home=None):
    """Decide what to sync. Returns dict(kind, path): kind in repo|folder|none."""
    home = os.path.realpath(home or str(Path.home()))
    c = os.path.realpath(cwd)
    in_home = c.startswith(home + "/")
    if c in ("/", home, "/tmp") or (not in_home and (c.startswith("/tmp/") or c.startswith("/private/tmp"))):
        return {"kind": "none", "path": None, "why": f"session folder {c} is $HOME, / or /tmp: transcript only"}
    g = git_info(c)
    if g:
        if os.path.realpath(g["root"]) in ("/", home):
            return {"kind": "folder", "path": c, "why": "git root is $HOME: syncing only the session folder", "git": None}
        return {"kind": "repo", "path": os.path.realpath(g["root"]), "git": g}
    return {"kind": "folder", "path": c, "why": "no git repo: syncing exactly the session folder"}


def shared_root(home=None):
    p = Path(home or Path.home()) / "shared"
    return os.path.realpath(p) if (p / "README.txt").exists() else None


def map_destination(project, src_home, t_home, t_projects, shared=None):
    """Where the project lands on the target (before the 'exists' check). Returns (path, mode)."""
    src_home = os.path.realpath(src_home)
    p = os.path.realpath(project)
    if shared and (p == shared or p.startswith(shared + "/")):
        rel = os.path.relpath(p, shared)
        return (t_home.rstrip("/") + "/shared" + ("" if rel == "." else "/" + rel)), "shared"
    for base in (os.path.join(src_home, "projects"), os.path.join(src_home, "Projects"),
                 os.path.join(src_home, "PycharmProjects")):
        if p.startswith(base + "/"):
            return t_projects.rstrip("/") + "/" + os.path.relpath(p, base), "copy"
    if p.startswith(src_home + "/"):
        return t_home.rstrip("/") + "/" + os.path.relpath(p, src_home), "copy"
    return t_projects.rstrip("/") + "/" + os.path.basename(p), "copy"


def free_destination(dst, sid, probe, into_existing=False):
    """Never write into someone else's working tree unless asked: <dst>, else <dst>-mv-<sid8>, then -2, -3...
    probe(path) -> missing | empty | nonempty | unknown. Returns (path, renamed)."""
    if into_existing or probe(dst) in ("missing", "empty"):
        return dst, False
    tag = f"-mv-{sid[:8]}"
    base = re.sub(re.escape(tag) + r"(-\d+)?$", "", dst) + tag
    for path in [base] + [f"{base}-{n}" for n in range(2, 50)]:
        if path != dst and probe(path) in ("missing", "empty"):
            return path, True
    raise RuntimeError(f"no free folder next to {dst} on the target")


# ---------------------------------------------------------------- remote probe
PROBE = r'''
printf 'hostname=%s\n' "$(hostname)"
printf 'home=%s\n' "$HOME"
for d in projects Projects PycharmProjects code dev repos src work; do
  if [ -d "$HOME/$d" ]; then printf 'projects=%s\n' "$HOME/$d"; break; fi
done
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
for c in claude codex rsync python3 hc; do printf 'cmd_%s=%s\n' "$c" "$(command -v $c 2>/dev/null)"; done
printf 'claude_version=%s\n' "$(claude --version 2>/dev/null | head -1)"
printf 'codex_version=%s\n' "$(codex --version 2>/dev/null | head -1)"
printf 'codex_home=%s\n' "${CODEX_HOME:-$HOME/.codex}"
if command -v codex >/dev/null; then
  codex resume --help 2>/dev/null | grep -q -e --no-daemon && echo codex_no_daemon=yes
fi
printf 'df_kb=%s\n' "$(df -Pk "$HOME" 2>/dev/null | awk 'NR==2{print $4}')"
'''


def parse_kv(text):
    d = {}
    for ln in text.splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d.setdefault(k.strip(), v.strip())
    return d


def probe_dir(host, path):
    q = shlex.quote(path)
    rc, out, _ = ssh(host, f'if [ -d {q} ]; then if [ -n "$(ls -A {q} 2>/dev/null)" ]; then echo nonempty; '
                           f'else echo empty; fi; else echo missing; fi')
    return out.strip() if rc == 0 else "unknown"


def same_repo_there(host, path, first):
    """True when path on the target is a git checkout that shares this repo's first commit."""
    if not first:
        return False
    rc, _, _ = ssh(host, f"git -C {shlex.quote(path)} rev-parse --show-toplevel >/dev/null 2>&1 && "
                         f"git -C {shlex.quote(path)} cat-file -e {first}^{{commit}} 2>/dev/null")
    return rc == 0


# ---------------------------------------------------------------- preflight
def preflight(target_spec, into_existing=False, transcript_only=False, terminal=None, when_idle=False):
    hosts = load_hosts()
    checks, info = [], {}

    def check(name, ok, detail="", level="block"):
        checks.append({"check": name, "ok": bool(ok), "level": "ok" if ok else level, "detail": detail})
        return ok

    try:
        tkey = resolve_target(target_spec, hosts)
    except ValueError as e:
        check("target known", False, str(e))
        return {"ok": False, "checks": checks, "info": info}
    t = hosts[tkey]
    me = self_host_key(hosts)
    info.update(target=tkey, ssh=t["ssh"], hc=t.get("hc", tkey), source=me or socket.gethostname())
    check("target known", True, f"{target_spec} -> {tkey}")
    if not check("target is another machine", tkey != me, f"this machine is {me}"):
        return {"ok": False, "checks": checks, "info": info}

    term = hc_terminal(tid=terminal)
    try:
        sess = find_terminal_session(term) if terminal else find_session()
        info["session"] = sess
        if _SHIMS and sess.get("version"):
            os.environ["MOVE_SESSION_LOCAL_VERSION"] = sess["version"]  # fake target reports the same version
        check("session found", True, f"{sess['agent']} {sess['sid']} (pid {sess['pid']})")
    except LookupError as e:
        check("session found", False, str(e))
        return {"ok": False, "checks": checks, "info": info}
    agent = sess["agent"]
    info["agent"] = agent

    if agent == "codex":
        tr = sess.get("rollout")
        check("rollout in ~/.codex/sessions", bool(tr) and tr.endswith(".jsonl"),
              tr or "no rollout-*-<CODEX_THREAD_ID>.jsonl found", level="warn" if DRY else "block")
        nonet = os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1"
        check("Codex sandbox allows ssh", not nonet,
              "" if not nonet else "this command ran inside the Codex sandbox without network: run move-session "
                                   "again with escalated permissions (outside the sandbox)")
    else:
        tr = next(iter((Path.home() / ".claude" / "projects").glob(f"*/{sess['sid']}.jsonl")), None)
        tr = str(tr) if tr else None
        check("transcript in ~/.claude/projects", bool(tr), "" if tr else
              "claude-move reads ~/.claude only (CLAUDE_CONFIG_DIR is not supported)", level="warn" if DRY else "block")
    info["transcript"] = tr

    info["terminal"] = term
    check("runs in an hc terminal", bool(term), (f"{term['id']} keep={term.get('keep')}" if term else
                                                 "no HC_TERMINAL_ID: the source is stopped with SIGTERM and the "
                                                 "target is still started with hc"), level="warn")
    rc, _, err = run(["hc", "machine", "ls"], timeout=15)
    check("hc available here", rc == 0, err.strip()[:200])

    if terminal:
        st = session_state(sess, term)
        info["state"] = st
        why = {"waiting": "it waits for your answer: answer it first", "busy": "it is working: wait until it finishes",
               "gone": "it has ended"}.get(st, "")
        check("session is idle", st == "idle" or (when_idle and st == "busy"), why)
    helpers = live_helpers(term, hosts[me].get("hc", me) if me else None) if term else []
    ends = [h for h in helpers if h["ends"]]
    info["helpers"] = helpers
    check("no running helpers", not ends, "" if not ends else "they would end with it: "
          + ", ".join(h["name"] or h["address"] for h in ends) + ". Finish or close them first")
    busy = active_job(sess["sid"])
    check("no other move of this session", not busy, f"job {busy['job']} is running" if busy else "")

    proj = choose_project(sess["cwd"])
    info["project"] = proj
    check("project chosen", True, f"{proj['kind']}: {proj.get('path') or '-'} {proj.get('why', '')}".strip(),
          level="warn")

    if transcript_only:
        rc, out, err = run(["hc", "exec", "--on", info["hc"],
                            'printf "%s\\n%s\\n%s" "$HOME" "${CODEX_HOME:-$HOME/.codex}" '
                            '"$(PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH command -v ' + agent + ')"'], timeout=30)
        parts = (out.strip().splitlines() + ["", "", ""])[:3]
        check("target reachable over hc", rc == 0 and parts[0], err.strip()[:200])
        check(f"{agent} on target", bool(parts[2]), parts[2])
        info["target_home"] = parts[0]
        info["remote"] = {"home": parts[0], "codex_home": parts[1]}
        info["dst_cwd"] = f"{parts[0]}/cc-moved/{sess['sid']}"
        info["mode"] = "transcript-only"
        ok = all(c["ok"] or c["level"] != "block" for c in checks)
        return {"ok": ok, "checks": checks, "info": info}

    rc, out, err = ssh(t["ssh"], PROBE, timeout=25)
    if not check("ssh to target", rc == 0, f"{t['ssh']} ok" if rc == 0 else (err.strip()[:300] or f"exit {rc}")):
        check("hint", False, "fix ssh, or move the transcript only with --transcript-only (files are NOT synced)",
              level="warn")
        return {"ok": False, "checks": checks, "info": info}
    r = parse_kv(out)
    info["remote"] = r
    t_home, t_proj = r.get("home", ""), r.get("projects") or r.get("home", "")
    check("rsync here", bool(_which("rsync")), "")
    check("rsync on target", bool(r.get("cmd_rsync")), r.get("cmd_rsync", ""))
    check("python3 on target", bool(r.get("cmd_python3")), "")
    check("hc on target", bool(r.get("cmd_hc")), r.get("cmd_hc", ""))
    check(f"{agent} on target", bool(r.get(f"cmd_{agent}")), r.get(f"cmd_{agent}", ""))
    if r.get(f"cmd_{agent}") and r.get("cmd_hc"):  # logged out, the copy would open but could not go on
        ask = "codex login status" if agent == "codex" else "claude auth status"
        # Over hc, as the copy will run: a plain ssh login cannot read the Mac's keychain and always says "logged out".
        _, out, _ = run(["hc", "exec", "--on", info["hc"], "sh", "-c", 'PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"; '
                         f"{ask} >/dev/null 2>&1 && echo login=yes || echo login=no"], timeout=40)
        gone = parse_kv(out).get("login") == "no"
        check(f"{agent} logged in on target", not gone, "" if not gone else
              f"log in there first ({'codex login' if agent == 'codex' else 'claude auth login'})")
    lv = sess.get("version") or ""
    if not lv:
        _, out_v, _ = run([agent, "--version"], timeout=20)
        lv = out_v.strip().splitlines()[0] if out_v.strip() else "?"
    tv = r.get(f"{agent}_version") or "?"
    num = lambda v: (re.search(r"\d+(\.\d+)+", v) or [None])[0]
    check(f"same {agent} version", num(lv) is not None and num(lv) == num(tv), f"here {lv}, target {tv}", level="warn")
    back = me or ""
    if back:
        rc2, _, err2 = ssh(t["ssh"], f"ssh -o BatchMode=yes -o ConnectTimeout=6 {shlex.quote(hosts[back]['ssh'])} true",
                           timeout=25)
        check("ssh back from target", rc2 == 0, "" if rc2 == 0 else (err2.strip()[:200] or f"exit {rc2}") + " (only needed to move back later)", level="warn")

    if proj["kind"] != "none":
        g = proj.get("git") or {}
        look = lambda p: map_destination(p, str(Path.home()), t_home, t_proj, shared_root())
        dst, mode = look(proj["path"])
        repo_there = None
        if mode == "copy":
            seen = {}
            probe = lambda p: seen.setdefault(p, probe_dir(t["ssh"], p))
            try:
                dst2, renamed = free_destination(dst, sess["sid"], probe, into_existing)
            except RuntimeError as e:
                check("target folder free", False, str(e))
                return {"ok": False, "checks": checks, "info": info}
            if g.get("linked"):
                there = look(g["main"])[0]
                mode, repo_there = ("worktree", there) if same_repo_there(t["ssh"], there, g.get("first")) else ("clone", None)
            elif renamed and not g.get("submodules") and same_repo_there(t["ssh"], dst, g.get("first")):
                mode, repo_there = "worktree", dst
            if g.get("linked"):
                check("worktree can be moved", g.get("first") and not g.get("submodules") and not into_existing,
                      "a linked worktree without commits, with submodules or into an existing folder is not supported"
                      if not g.get("first") or g.get("submodules") or into_existing else f"arrives as a {mode}")
            if renamed:
                check("target folder free", False, f"{dst} already has files; using {dst2} "
                                                   "(pass --into-existing to sync into it)", level="warn")
            else:
                check("target folder free", True, f"{dst2} ({seen.get(dst, 'into existing')})")
            info["renamed"] = renamed
        else:
            dst2 = dst
        info.update(dst_project=dst2, mode=mode, repo_there=repo_there)
        rel = os.path.relpath(os.path.realpath(sess["cwd"]), proj["path"])
        info["dst_cwd"] = dst2 if rel == "." else f"{dst2}/{rel}"
        kb = _du_kb(proj["path"]) if mode != "shared" else 0
        info["size_kb"] = kb
        free = int(r.get("df_kb") or 0)
        check("disk space on target", mode == "shared" or free > kb * 2 + 100_000, f"need ~{kb} KB, free {free} KB")
    else:
        info.update(dst_project=None, mode="transcript", dst_cwd=t_home)
    ok = all(c["ok"] or c["level"] != "block" for c in checks)
    return {"ok": ok, "checks": checks, "info": info}


def _which(c):
    return shutil.which(c)


def _du_kb(path):
    rc, out, _ = run(["du", "-sk", path], timeout=60)
    try:
        return int(out.split()[0])
    except (IndexError, ValueError):
        return 0


# ---------------------------------------------------------------- claude-move glue
def claude_move_env(pf, tmp):
    """Write a claude-move config for exactly this move and return the env to run it with."""
    i = pf["info"]
    me = "src"
    src = {"hostnames": [socket.gethostname()], "home": str(Path.home()),
           "projects_dir": str(Path.home() / "projects") if (Path.home() / "projects").is_dir() else str(Path.home())}
    if i.get("dst_project"):
        src["extra_path_maps"] = {i["project"]["path"]: i["dst_project"]}
    r = i.get("remote", {})
    cfg = {"launcher": "none", "default_target": i["target"],
           "machines": {me: src, i["target"]: {"ssh": i["ssh"], "home": r.get("home"),
                                              "projects_dir": r.get("projects") or r.get("home")}}}
    d = Path(tmp) / "claude-move"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text(json.dumps(cfg, indent=2))
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp), CLAUDE_MOVE_MACHINE=me)
    for k in list(env):
        if k.startswith("HC_TERMINAL"):
            env.pop(k)
    return env


def claude_move_args(pf, dry_run):
    i = pf["info"]
    a = [sys.executable, str(CLAUDE_MOVE), "push", i["target"], i["session"]["sid"], "--no-launch", "--keep-running",
         "--limit", "25"]  # this session is among the newest; scanning hundreds of big transcripts is slow
    if dry_run:
        a.append("--dry-run")
    if i.get("dst_project"):
        a += ["--project", i["project"]["path"]]
        if i.get("mode") != "copy":
            a += ["--exclude", "*"]  # shared storage, or git_arrival copied the files: map paths, copy nothing
        for w in (i["project"].get("git") or {}).get("inner") or []:
            a += ["--exclude", f"/{w}/"]  # other sessions' worktrees inside this checkout
    else:
        a.append("--no-project")
    return a


# ---------------------------------------------------------------- output
def print_checks(pf):
    for c in pf["checks"]:
        mark = {"ok": "PASS", "warn": "WARN", "block": "FAIL"}[c["level"]]
        print(f"  [{mark}] {c['check']}" + (f": {c['detail']}" if c["detail"] else ""))


def resume_word(agent):
    return "codex resume" if agent == "codex" else "claude --resume"


def summary(pf):
    i = pf["info"]
    s = i.get("session") or {}
    p = i.get("project") or {}
    lines = [f"Session : {s.get('sid')}  ({s.get('cwd')})",
             f"Route   : {i.get('source')} -> {i.get('target')}",
             f"Files   : {p.get('kind')} {p.get('path') or ''} -> {i.get('dst_project') or '(none)'} [{i.get('mode')}]",
             f"Size    : ~{i.get('size_kb', 0)} KB",
             f"Resume  : {resume_word(i.get('agent'))} {s.get('sid')} in {i.get('dst_cwd')} on {i.get('target')} (hc run)"]
    g = p.get("git")
    if g:
        lines.insert(3, f"Git     : HEAD {g['head']}, {g['dirty']} changed, {g['untracked']} untracked (all copied)")
    if i.get("mode") == "worktree":
        lines.append(f"Arrives : as a git worktree of {i.get('repo_there')} there, with this branch's commits; "
                     "staged changes arrive unstaged")
    elif i.get("mode") == "clone":
        lines.append("Arrives : as a new clone with this branch's commits only; staged changes arrive unstaged")
    return "\n".join(lines)


# ---------------------------------------------------------------- commands
def as_json(pf, **kw):
    """The machine-readable form of a preflight: only what a caller needs, no transcript paths."""
    i = pf["info"]
    s, p = i.get("session") or {}, i.get("project") or {}
    g = p.get("git") or {}
    return {"contract": CONTRACT, "ok": pf["ok"], "checks": pf["checks"], "source": i.get("source"),
            "target": i.get("target"), "agent": i.get("agent"), "sid": s.get("sid"), "state": i.get("state"),
            "cwd": s.get("cwd"), "dst_cwd": i.get("dst_cwd"), "dst_project": i.get("dst_project"),
            "files": p.get("kind"), "mode": i.get("mode"), "renamed": bool(i.get("renamed")),
            "size_kb": i.get("size_kb", 0),
            "git": {k: g.get(k) for k in ("head", "branch", "dirty", "untracked")} if g else None, **kw}


def checked(a):
    return preflight(a.target, a.into_existing, a.transcript_only, a.terminal, a.when_idle)


def cmd_preflight(a):
    pf = checked(a)
    if a.json:
        print(json.dumps(as_json(pf), indent=2))
    else:
        print_checks(pf)
        print("PREFLIGHT " + ("OK" if pf["ok"] else "FAILED"))
    return 0 if pf["ok"] else 1


def cmd_plan(a):
    pf = checked(a)
    if a.json:  # the checks decide; the dry run below only adds detail for a person
        print(json.dumps(as_json(pf), indent=2))
        return 0 if pf["ok"] else 1
    print_checks(pf)
    if not pf["ok"]:
        print("PLAN FAILED: fix the FAIL lines above; nothing was changed.")
        return 1
    print(summary(pf))
    i = pf["info"]
    if i.get("agent") == "codex":
        if i.get("mode") == "copy":
            rc, out, err = run(rsync_cmd(pf, dry_run=True), timeout=300)
            n = re.search(r"Number of regular files transferred: ([\d,]+)", out) or re.search(r"Number of files transferred: ([\d,]+)", out)
            print(f"rsync dry run: {n.group(1) if n else '?'} files to copy" if rc == 0 else
                  f"rsync dry run FAILED: {(out + err).strip()[-400:]}")
            if rc != 0:
                print("PLAN FAILED: rsync dry run failed; nothing was changed.")
                return 1
        print(f"Rollout : {i.get('transcript')} -> {i['target']} ~/.codex/sessions (paths rewritten)")
    elif not i.get("transcript"):
        print("claude-move dry run: skipped (no transcript under ~/.claude; test mode)")
    elif i.get("mode") != "transcript-only":
        with tempfile.TemporaryDirectory(prefix="move-session-") as tmp:
            rc, out, err = run(claude_move_args(pf, dry_run=True), timeout=300, env=claude_move_env(pf, tmp))
        print("claude-move dry run:")
        print("  " + (out + err).strip().replace("\n", "\n  "))
        if rc != 0:
            print("PLAN FAILED: claude-move dry run failed; nothing was changed.")
            return 1
    print("PLAN OK. Nothing changed yet. Ask the user to confirm, then run: move-session go "
          + a.target + (" --into-existing" if a.into_existing else "") + (" --transcript-only" if a.transcript_only else ""))
    return 0


# Jobs: one state file per move, state-<job>.json in STATE_DIR, written by the worker at every step.
# step: queued waiting copying starting confirming stopping | done failed cancelled. ok: null while it runs.
def state_path(job):
    return STATE_DIR / f"state-{job}.json"


def write_state(st):
    st["updated"] = time.time()
    tmp = state_path(st["job"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2))
    os.replace(tmp, state_path(st["job"]))


def read_states():
    out = []
    for f in STATE_DIR.glob("state-*.json") if STATE_DIR.is_dir() else []:
        try:
            st = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if st.get("ok") is None and time.time() - st.get("updated", 0) > 20 and not pid_alive(st.get("worker")):
            st.update(ok=False, step="failed", error="the move ended unexpectedly (machine restarted?). "
                      "The original was " + ("stopped" if st.get("stopped") else "not stopped"))
        out.append(st)
    return sorted(out, key=lambda x: x.get("started", 0))


def active_job(sid):
    return next((st for st in read_states() if st.get("sid") == sid and st.get("ok") is None), None)


def cmd_go(a):
    pf = checked(a)
    if not pf["ok"]:
        if a.json:
            print(json.dumps(as_json(pf, job=None), indent=2))
        else:
            print_checks(pf)
            print("NOT MOVED: preflight failed; this session keeps running here.")
        return 1
    i = pf["info"]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    sid = i["session"]["sid"]
    jid = f"{sid[:8]}-{int(time.time())}"
    job = STATE_DIR / f"job-{jid}.json"
    log_file = STATE_DIR / f"move-{jid}.log"
    note = a.note or ("wait" if a.terminal else "continue")
    job.write_text(json.dumps({"job": jid, "pf": pf, "transcript_only": a.transcript_only, "log": str(log_file),
                               "labels": a.label or [], "note": note, "when_idle": a.when_idle}, indent=2))
    (STATE_DIR / "last-log").write_text(str(log_file))
    if DRY:
        print(f"DRY: would start worker for job {job}")
        print(summary(pf))
        return 0
    term = i.get("terminal") or {}
    st = {"job": jid, "sid": sid, "agent": i["agent"], "source": i["source"], "target": i["target"],
          "terminal": term.get("id"), "step": "queued", "ok": None, "stopped": False, "error": None, "warning": None,
          "address": None, "cwd": i["session"]["cwd"], "dst_cwd": i.get("dst_cwd"), "log": str(log_file),
          "started": time.time(), "worker": None}
    write_state(st)
    if not start_worker(job, log_file):
        st.update(ok=False, step="failed", error="could not start the worker; nothing was changed")
        write_state(st)
        print(json.dumps(as_json({**pf, "ok": False}, job=jid, error=st["error"]), indent=2) if a.json
              else "NOT MOVED: " + st["error"])
        return 1
    if a.json:
        print(json.dumps(as_json(pf, job=jid, log=str(log_file)), indent=2))
        return 0
    print(summary(pf))
    print(f"MOVE STARTED. Log (on {i['source']}): {log_file}")
    print("This session moves as soon as this turn ends (the worker waits until it is idle) and closes here once the "
          "copy is confirmed. End your turn now with a one-line note to the user; do not run more tools."
          if not a.terminal else f"Job {jid}. Follow it with: move-session status --job {jid}")
    return 0


def start_worker(job, log_file):
    """In an hc terminal of its own, so it outlives the caller (a tool call, `hc exec`, the Herdr window)."""
    me = [sys.executable, str(Path(__file__).resolve()), "_worker", str(job)]
    keep = [f"{k}={v}" for k, v in os.environ.items() if k.startswith("MOVE_SESSION_") or k in ("PATH", "CODEX_HOME")]
    rc, _, _ = run(["hc", "run", "--json", "--bg", "--rm", "--no-parent", "--no-notify", "--cwd", str(STATE_DIR),
                    "--", "env", *keep, *me], timeout=30)
    if rc == 0:
        return True
    try:
        with open(log_file, "a") as lf:
            subprocess.Popen(me, stdin=subprocess.DEVNULL, stdout=lf, stderr=lf, start_new_session=True, close_fds=True,
                             env={k: v for k, v in os.environ.items() if not k.startswith("HC_TERMINAL")})
        return True
    except OSError:
        return False


def cmd_status(a):
    states = read_states()
    if a.job:
        states = [st for st in states if st["job"] == a.job]
    if a.json:
        print(json.dumps({"contract": CONTRACT, "jobs": states[-20:]}, indent=2))
        return 0
    if not states:
        print("no such move on this machine" if a.job else "no move has run on this machine")
        return 1
    st = states[-1]
    print(f"Log: {st['log']}")
    if Path(st["log"]).is_file():
        print("".join(Path(st["log"]).read_text().splitlines(True)[-40:]))
    print(json.dumps(st, indent=2))
    return 0


def cmd_cancel(a):
    st = next((x for x in read_states() if x["job"] == a.job), None)
    ok = bool(st) and st.get("ok") is None and st.get("step") != "stopping"
    if ok:
        (STATE_DIR / f"cancel-{a.job}").write_text("")
    msg = "cancelling; the original keeps running" if ok else "too late to cancel" if st else "no such move"
    print(json.dumps({"contract": CONTRACT, "ok": ok, "message": msg}) if a.json else msg)
    return 0 if ok else 1


# ---------------------------------------------------------------- worker (detached)
def log(msg):
    print(time.strftime("%H:%M:%S ") + msg, flush=True)


def codex_turn_done(rollout):
    """True when the rollout's last event ends a turn (the model finished replying)."""
    try:
        with open(rollout, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            lines = [ln for ln in f.read().decode("utf-8", "replace").splitlines() if ln.strip()]
        o = json.loads(lines[-1])
    except (OSError, ValueError, IndexError):
        return False
    return o.get("type") == "event_msg" and (o.get("payload") or {}).get("type") in ("task_complete", "turn_aborted")


class MoveError(RuntimeError):
    """The move cannot go on; the message is for the user."""


class Cancelled(MoveError):
    pass


def wait_idle(sess, term, timeout=180, check=lambda: None):
    """Wait until the session is between turns; raise MoveError when it is not in time."""
    t0, st = time.time(), "busy"
    time.sleep(2)
    while time.time() - t0 < timeout:
        check()
        st = session_state(sess, term)
        if st == "gone":
            raise MoveError("the session ended before the move")
        if st == "idle":
            time.sleep(1.5)
            if session_state(sess, term) == "idle":
                return
        time.sleep(1)
    raise MoveError("the session waits for your answer" if st == "waiting"
                    else f"the session stayed busy for {int(timeout // 60)} min")


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_source(pf):
    """Stop the original. False only when it certainly still runs: once its terminal was killed it is ending, however
    slowly, and then the copy must stay."""
    sess, term = pf["info"]["session"], pf["info"].get("terminal")
    if term:
        if (hc_terminal(tid=term["id"]) or term).get("keep"):  # else hc would start it again after the kill
            rc, _, err = run(["hc", "keep", "--off", term["id"]], timeout=15)
            log(f"hc keep --off {term['id']}: rc={rc} {err.strip()}")
        rc, _, err = run(["hc", "kill", term["id"]], timeout=60)
        log(f"hc kill {term['id']}: rc={rc} {err.strip()}")
        if rc != 0 and pid_alive(sess.get("pid")) and (hc_terminal(tid=term["id"]) or {}).get("state") != "finished":
            return False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for n in range(50):
            if not pid_alive(sess.get("pid")):
                return True
            if n == (15 if term else 0):
                try:
                    os.kill(sess["pid"], sig)
                    log(f"sent {sig.name} to {sess['pid']}")
                except OSError:
                    pass
            time.sleep(0.3)
    log(f"process {sess.get('pid')} is still there after SIGKILL")
    return True


def resume_cmd(pf, prompt=None):
    """The agent's resume command with the model and permission flags of the program that runs now."""
    sess, term = pf["info"]["session"], pf["info"].get("terminal") or {}
    agent = sess.get("agent") or "claude"
    flags = passthrough_args(term.get("fg_argv"), agent) or passthrough_args(term.get("argv"), agent)
    tail = [prompt] if prompt else []
    if agent == "codex":
        daemon = ["--no-daemon"] if (pf["info"].get("remote") or {}).get("codex_no_daemon") == "yes" else []
        return ["codex", "resume", *daemon, *flags, sess["sid"], *tail]
    return [*RESUME_ENV, "claude", "--resume", sess["sid"], *flags, *tail]


def rsync_cmd(pf, dry_run=False):
    i = pf["info"]
    src = i["project"]["path"].rstrip("/") + "/"
    a = ["rsync", "-a", "-e", "ssh -o BatchMode=yes -o ConnectTimeout=8"]
    if dry_run:
        a += ["-n", "--stats"]
    for w in (i["project"].get("git") or {}).get("inner") or []:
        a += ["--exclude", f"/{w}/"]
    return a + [src, f"{i['ssh']}:{i['dst_project'].rstrip('/')}/"]


def default_excludes():
    sys.path.insert(0, str(CLAUDE_MOVE.parent.parent))
    try:
        from claude_move.config import DEFAULT_EXCLUDES
        return list(DEFAULT_EXCLUDES)
    finally:
        sys.path.pop(0)


# On the target: $1 repo there ("" makes a new one in $2), $2 destination, $3 ref, $4 branch, $5 suffix, $6 origin.
ARRIVE = r"""
set -e
export GIT_LFS_SKIP_SMUDGE=1
g() { git -c core.hooksPath=/dev/null "$@"; }
if [ -n "$1" ]; then
  repo=$1; new=
  mkdir -p "$(dirname "$2")"
  if [ -z "$4" ]; then
    g -C "$repo" worktree add -q --detach "$2" "$3" >&2; b="(detached)"
  elif ! g -C "$repo" show-ref -q --verify "refs/heads/$4"; then
    g -C "$repo" worktree add -q --no-track -b "$4" "$2" "$3" >&2; b=$4; new=1
  elif [ "$(g -C "$repo" rev-parse "refs/heads/$4")" = "$(g -C "$repo" rev-parse "$3^{commit}")" ] &&
       g -C "$repo" worktree add -q "$2" "$4" 2>/dev/null; then b=$4
  else
    base=${4%-mv-"$5"*}-mv-$5; b=$base; n=2  # a session moved before does not collect suffixes
    while g -C "$repo" show-ref -q --verify "refs/heads/$b"; do b=$base-$n; n=$((n+1)); done
    g -C "$repo" worktree add -q --no-track -b "$b" "$2" "$3" >&2; new=1
  fi
else
  repo=$2; b=${4:-(detached)}; new=1
  if [ -n "$4" ]; then g -C "$2" checkout -q -B "$4" "$3" >&2; else g -C "$2" checkout -q --detach "$3" >&2; fi
  [ -z "$6" ] || g -C "$2" remote add origin "$6"
fi
g -C "$repo" update-ref -d "$3"
if [ -n "$new" ] && [ -n "$4" ] && g -C "$2" show-ref -q --verify "refs/remotes/origin/$4"; then
  g -C "$2" branch -q --set-upstream-to="origin/$4" >/dev/null 2>&1 || true
fi
printf 'branch=%s\n' "$b"
"""


def git_arrival(pf, exe=None):
    """Bring a repo over as a worktree of the one there (mode worktree) or a new clone of this commit (mode clone),
    then make its files equal to the ones here. Touches no existing branch or folder on the target."""
    exe = exe or run
    i = pf["info"]
    g, host, dst, sid8 = i["project"]["git"], i["ssh"], i["dst_project"], i["session"]["sid"][:8]
    there = i.get("repo_there") or ""
    ref = f"refs/move-session/{sid8}"
    q = shlex.quote
    if not there:
        rc, _, err = ssh(host, f"git init -q {q(dst)}", timeout=30)
        if rc:
            raise MoveError(f"git init on the target failed: {err.strip()[:300]}")
    env = dict(os.environ, GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=8")
    rc, _, err = exe(["git", "-C", i["project"]["path"], "push", "-q", "--no-verify", f"{host}:{there or dst}",
                      f"+HEAD:{ref}"], timeout=1800, env=env)
    if rc:
        raise MoveError(f"could not send the commit to the target: {err.strip()[-300:]}")
    args = " ".join(q(x or "") for x in (there, dst, ref, g.get("branch"), sid8, g.get("origin")))
    rc, out, err = ssh(host, f"sh -c {q(ARRIVE)} arrive {args}", timeout=600)
    if rc:
        raise MoveError(f"git worktree on the target failed: {err.strip()[-300:]}")
    i["dst_branch"] = parse_kv(out).get("branch")
    log(f"git: {i['mode']} at {dst}, branch {i['dst_branch']}")
    # --delete is safe: dst is a folder made just now. It brings over uncommitted deletions.
    a = ["rsync", "-a", "--delete", "-e", "ssh -o BatchMode=yes -o ConnectTimeout=8", "--exclude", "/.git"]
    for x in default_excludes() + [f"/{w}/" for w in g.get("inner") or []]:
        a += ["--exclude", x]
    rc, out, err = exe(a + [i["project"]["path"].rstrip("/") + "/", f"{host}:{dst.rstrip('/')}/"], timeout=1800)
    if rc:
        raise MoveError(f"rsync failed: {(out + err).strip()[-300:]}")


def rewrite_paths(text, pairs):
    """Replace path prefixes inside JSON text (longest first), the way claude-move rewrites transcripts."""
    for old, new in sorted({(o, n) for o, n in pairs if o and n and o != n}, key=lambda x: -len(x[0])):
        text = text.replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1])
    return text


def codex_move(pf, transcript_only, exe=None):
    """Files with rsync (unless transcript-only/shared), rollout via hc with paths rewritten, trust on target."""
    i = pf["info"]
    sess, on, r = i["session"], i["hc"], i.get("remote") or {}
    roll = Path(sess["rollout"])
    t_home = r.get("home") or i.get("target_home")
    pairs = [(sess["cwd"], i["dst_cwd"]), (str(Path.home()) + "/", t_home.rstrip("/") + "/")]
    if not transcript_only and i.get("dst_project"):
        pairs.append((i["project"]["path"], i["dst_project"]))
        if i.get("mode") == "copy":
            rc, _, err = ssh(i["ssh"], f"mkdir -p {shlex.quote(i['dst_project'])}", timeout=30)
            if rc:
                raise RuntimeError(f"mkdir on target failed: {err.strip()[:300]}")
            rc, out, err = (exe or run)(rsync_cmd(pf), timeout=1800)
            log(f"rsync: rc={rc} {(out + err).strip()[-300:]}")
            if rc:
                raise RuntimeError(f"rsync failed (exit {rc})")
    rel = roll.parent.relative_to(codex_home() / "sessions").as_posix()
    tdir = f"{(r.get('codex_home') or t_home + '/.codex').rstrip('/')}/sessions/{rel}"
    rc, _, err = run(["hc", "exec", "--on", on, f"mkdir -p {shlex.quote(tdir)} {shlex.quote(i['dst_cwd'])}"], timeout=30)
    if rc:
        raise RuntimeError(f"mkdir on target failed: {err.strip()[:300]}")
    text = rewrite_paths(roll.read_text(), pairs)
    rc, _, err = run(["hc", "file", "write", "--on", on, f"{tdir}/{roll.name}"], input_text=text, timeout=120)
    if rc:
        raise RuntimeError(f"rollout write failed: {err.strip()[:300]}")
    log(f"rollout written: {tdir}/{roll.name}")
    trust = ("python3 - <<'EOF'\nimport json, os\n"
             "p = os.path.join(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'config.toml')\n"
             "s = open(p).read() if os.path.exists(p) else ''\n"
             f"k = json.dumps({json.dumps(i['dst_cwd'])})\n"
             "if k not in s:\n"
             "    open(p, 'a').write(('' if not s or s.endswith(chr(10)) else chr(10)) + chr(10) + '[projects.' + k + ']'"
             " + chr(10) + 'trust_level = \"trusted\"' + chr(10))\n"
             "EOF")
    rc, _, err = run(["hc", "exec", "--on", on, trust], timeout=30)
    log(f"codex trust entry on target: rc={rc} {err.strip()[:200]}")


def hc_launch(on, cwd, name, argv, labels=()):
    base = ["hc", "run", "--json", "--bg", "--no-parent", "--keep", "--cwd", cwd]
    if on:
        base += ["--on", on]
    for lab in labels:
        base += ["--label", lab]
    for nm in ([name, f"{name}-mv"] if name else [None]):
        cmd = base + (["--name", nm] if nm else []) + ["--"] + argv
        rc, out, err = run(cmd, timeout=60)
        if rc == 0:
            try:
                return json.loads(out).get("address") or out.strip()
            except ValueError:
                return out.strip()
        log(f"hc run failed (name={nm}): {err.strip()[:300]}")
    return None


def transcript_only_move(pf):
    """cc-move logic: copy transcript (+companion dir) over hc, rewrite cwd, trust the folder."""
    i = pf["info"]
    sess, on, dcwd = i["session"], i["hc"], i["dst_cwd"]
    src = next(iter((Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects").glob(f"*/{sess['sid']}.jsonl")), None)
    if not src:
        raise RuntimeError("transcript not found")
    slug = "".join(ch if ch.isalnum() else "-" for ch in dcwd)
    dproj = f"{i['target_home']}/.claude/projects/{slug}"
    out = []
    for ln in src.read_text().splitlines(True):
        try:
            o = json.loads(ln)
            if isinstance(o, dict) and o.get("cwd") == sess["cwd"]:
                o["cwd"] = dcwd
                ln = json.dumps(o, ensure_ascii=False) + "\n"
        except ValueError:
            pass
        out.append(ln)
    rc, _, err = run(["hc", "exec", "--on", on, f"mkdir -p {shlex.quote(dcwd)} {shlex.quote(dproj)}"], timeout=30)
    if rc:
        raise RuntimeError(f"mkdir on target failed: {err}")
    rc, _, err = run(["hc", "file", "write", "--on", on, f"{dproj}/{sess['sid']}.jsonl"], input_text="".join(out),
                     timeout=120)
    if rc:
        raise RuntimeError(f"transcript write failed: {err}")
    comp = src.parent / sess["sid"]
    if comp.is_dir():
        tar = subprocess.run(["tar", "-C", str(src.parent), "-cf", "-", sess["sid"]], capture_output=True)
        p = subprocess.run(["hc", "exec", "--on", on, "-i", f"tar -C {shlex.quote(dproj)} -xf -"], input=tar.stdout,
                           capture_output=True, timeout=120)
        log(f"companion dir copied: rc={p.returncode}")
    trust = ("python3 - <<'EOF'\nimport json,os\np=os.path.expanduser('~/.claude.json')\n"
             "d=json.load(open(p)) if os.path.exists(p) else {}\n"
             f"d.setdefault('projects',{{}}).setdefault({json.dumps(dcwd)},{{}})['hasTrustDialogAccepted']=True\n"
             "t=p+'.mv-tmp'\njson.dump(d,open(t,'w'),indent=2)\nos.replace(t,p)\nEOF")
    rc, _, err = run(["hc", "exec", "--on", on, trust], timeout=30)
    log(f"trust entry on target: rc={rc} {err.strip()[:200]}")


def confirm_copy(pf, addr, check=lambda: None, timeout=120):
    """Wait until the copy is live, between turns and really this session; raise MoveError otherwise."""
    i = pf["info"]
    sess, t0, last = i["session"], time.time(), "it did not start"
    quiet = 0
    while time.time() - t0 < timeout:
        check()
        time.sleep(2)
        t = hc_terminal(tid=addr) or {}
        if t.get("state") == "finished":
            raise MoveError("the copy ended right after it started: " + screen_tail(addr))
        if t.get("state") != "live":
            last = "no answer from the target"
            continue
        if t.get("status") in ("blocked", "error"):
            raise MoveError(f"the copy is {t['status']}: " + screen_tail(addr))
        if sess["agent"] == "codex":
            # A login or update screen is a live `codex` too: it counts only with this conversation open, or when hc
            # knows it is idle.
            runs = any(os.path.basename(str(x)) == "codex" for x in t.get("fg_argv") or [])
            rc, _, _ = run(["hc", "exec", "--on", i["hc"], "sh", "-c", 'ls -l "/proc/$1/fd" 2>/dev/null | grep -q -e "$2" || '
                            'lsof -p "$1" 2>/dev/null | grep -q -e "$2"', "sh", str(t.get("fg_pid")), sess["sid"]], timeout=20)
            ready = runs and t.get("status") != "working" and (rc == 0 or t.get("status") in ("idle", "done"))
            quiet = quiet + 1 if ready else 0
            if quiet >= 3:
                return
            last = "Codex did not open the conversation"
            continue
        rc, out, _ = run(["hc", "exec", "--on", i["hc"], "cat", f".claude/sessions/{t.get('fg_pid')}.json"], timeout=20)
        try:
            d = json.loads(out) if rc == 0 else {}
        except ValueError:
            d = {}
        if d.get("sessionId") and d["sessionId"] != sess["sid"]:
            raise MoveError("the copy opened another session")
        if d.get("sessionId") == sess["sid"] and d.get("status") == "idle":
            return
        last = "Claude Code did not get ready: " + (d.get("status") or "no session yet")
    raise MoveError(f"{last} ({timeout} s): " + screen_tail(addr))


def screen_tail(addr):
    rc, out, _ = run(["hc", "read", addr, "--lines", "0"], timeout=20)
    lines = [ln.strip() for ln in out.splitlines() if re.search(r"\w", ln)] if rc == 0 else []
    return " / ".join(lines[-4:])[:300] or "(empty screen)"


def close_copy(addr):
    run(["hc", "keep", "--off", addr], timeout=20)
    rc, _, err = run(["hc", "kill", addr], timeout=30)
    run(["hc", "rm", addr], timeout=20)
    log(f"closed the copy {addr}: rc={rc} {err.strip()[:200]}")
    return rc == 0 or (hc_terminal(tid=addr) or {}).get("state") != "live"


def new_labels(term):
    """A space and a tab of its own on the target: without these labels Herdr does not show the terminal."""
    if not (term or {}).get("space"):
        return []
    return [f"herdr.space=sp{uuid.uuid4().hex}", f"herdr.tab=tb{uuid.uuid4().hex}"]


def worker(job_path):
    job = json.loads(Path(job_path).read_text())
    os.dup2(os.open(job["log"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 1)
    os.dup2(1, 2)
    for k in list(os.environ):
        if k.startswith("HC_TERMINAL"):
            os.environ.pop(k)
    pf, to = job["pf"], job.get("transcript_only")
    i = pf["info"]
    sess, term = i["session"], i.get("terminal") or {}
    try:
        st = json.loads(state_path(job["job"]).read_text())
    except (OSError, ValueError):
        st = {"job": job["job"], "sid": sess["sid"], "log": job["log"], "started": time.time()}
    st["worker"] = os.getpid()
    cancel = STATE_DIR / f"cancel-{job['job']}"
    fail_at = os.environ.get("MOVE_SESSION_FAIL_AT")  # test hook: fail at the start of this step
    log(f"=== move-session worker pid={os.getpid()} sid={sess['sid']} {i['source']} -> {i['target']} "
        f"mode={i.get('mode')} dst_cwd={i.get('dst_cwd')}")

    def check():
        if cancel.exists():
            raise Cancelled("cancelled")

    def step(name):
        check()
        st["step"] = name
        write_state(st)
        log(f"step: {name}")
        if fail_at == name:
            raise MoveError(f"injected failure at {name}")

    def exe(cmd, timeout=1800, env=None):
        """run(), but a cancel ends it."""
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            p = subprocess.Popen(cmd, stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env, start_new_session=True)
            t0 = time.time()
            try:
                while p.poll() is None:
                    check()
                    if time.time() - t0 > timeout:
                        raise MoveError(f"{cmd[0]} took longer than {timeout} s")
                    time.sleep(0.3)
            except MoveError:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait()
                raise
            out.seek(0), err.seek(0)
            return p.returncode, out.read(), err.read()

    addr, moved = None, False
    try:
        step("waiting")
        wait_idle(sess, term, timeout=12 * 3600 if job.get("when_idle") else 180, check=check)
        before = fingerprint(sess, i["transcript"])
        step("copying")
        if i.get("mode") in ("worktree", "clone"):
            git_arrival(pf, exe)
        if sess["agent"] == "codex":
            codex_move(pf, to, exe)
        elif to:
            transcript_only_move(pf)
        else:
            with tempfile.TemporaryDirectory(prefix="move-session-") as tmp:
                rc, out, err = exe(claude_move_args(pf, dry_run=False), env=claude_move_env(pf, tmp))
            log("claude-move output:\n" + (out + err))
            if rc != 0:
                raise MoveError("copying failed: " + (err or out).strip()[-300:])
        step("starting")
        addr = hc_launch(i["hc"], i["dst_cwd"], term.get("name"), resume_cmd(pf), job.get("labels") or new_labels(term))
        if not addr:
            raise MoveError(f"could not start {resume_word(sess['agent'])} on the target")
        st["address"] = addr
        step("confirming")
        confirm_copy(pf, addr, check)
        log(f"copy {addr} confirmed")
        if session_state(sess, term) != "idle" or fingerprint(sess, i["transcript"]) != before:
            raise MoveError("the original got new work during the move")
        if term and any(h["ends"] for h in live_helpers(term)):
            raise MoveError("the original started a helper during the move")
        step("stopping")
        if not stop_source(pf):
            raise MoveError("could not stop the original")
        st["stopped"] = moved = True
        log("original stopped")
    except Exception as e:  # noqa: BLE001 - whatever happens, never leave two copies
        log(f"ERROR: {type(e).__name__}: {e}")
        error = str(e) if isinstance(e, MoveError) else f"{type(e).__name__}: {e}"
        if addr and not close_copy(addr):
            st["warning"] = f"The copy {addr} could not be closed: close it by hand."
        else:
            st["address"] = None
        if st["step"] == "stopping" and term.get("keep"):
            run(["hc", "keep", term["id"]], timeout=15)
        st.update(ok=False, step="cancelled" if isinstance(e, Cancelled) else "failed", error=error)
    if moved:
        st.update(ok=True, step="done")
        write_state(st)
        rc, _, err = run(["hc", "send", addr, move_note(job)], timeout=90)
        if rc:
            st["warning"] = "The moved session did not get its note about the new machine: tell it yourself."
            log(f"note not sent: {err.strip()[:300]}")
    write_state(st)
    log("RESULT " + json.dumps(st))
    if cancel.exists():
        cancel.unlink()
    if term.get("parent"):
        run(["hc", "send", term["parent"], f"move-session: {sess['sid'][:8]} "
             + (f"moved to {i['target']} as {addr} ({i.get('dst_cwd')})" if moved
                else f"was NOT moved to {i['target']}: {st['error']}; it keeps running")], timeout=20)
    return 0 if moved else 1


def move_note(job):
    i = job["pf"]["info"]
    files = {"copy": "copied", "shared": "on the shared storage", "worktree": "in a git worktree of the repo here",
             "clone": "in a new clone of this branch"}.get("" if job.get("transcript_only") else i.get("mode"), "NOT copied")
    if i.get("dst_branch"):
        files += f", branch {i['dst_branch']}"
    text = (f"[move-session] This session was moved from {i['source']} ({i['session']['cwd']}) to {i['target']} "
            f"({i.get('dst_cwd')}); files: {files}. Background commands it had started are gone. "
            "Check `pwd` and, in a repo, `git status`, tell the user in one line that the move worked, then ")
    return text + ("continue the open task." if job.get("note") == "continue" else
                   "stop and wait for the user. Do not continue any task by yourself.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="move-session")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("preflight", "plan", "go"):
        s = sub.add_parser(name)
        s.add_argument("target")
        s.add_argument("--terminal", help="move the session in this hc terminal of this machine, not the one we run in")
        s.add_argument("--into-existing", action="store_true",
                       help="sync into the target folder even if it already has files")
        s.add_argument("--transcript-only", action="store_true",
                       help="fallback without ssh/rsync: copy only the transcript via hc; files are NOT synced")
        s.add_argument("--when-idle", action="store_true", help="a working session: move it when its turn ends (12 h)")
        s.add_argument("--label", action="append", metavar="K=V", help="label of the new terminal (herdr.space, herdr.tab)")
        s.add_argument("--note", choices=("wait", "continue"),
                       help="what the moved session does next (default: wait with --terminal, else continue)")
        s.add_argument("--json", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--job")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("cancel")
    s.add_argument("job")
    s.add_argument("--json", action="store_true")
    w = sub.add_parser("_worker")
    w.add_argument("job")
    a = p.parse_args(argv)
    if a.cmd == "_worker":
        return worker(a.job)
    return {"preflight": cmd_preflight, "plan": cmd_plan, "go": cmd_go, "status": cmd_status,
            "cancel": cmd_cancel}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
