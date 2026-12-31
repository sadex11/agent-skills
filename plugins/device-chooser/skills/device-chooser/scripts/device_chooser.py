#!/usr/bin/env python3
"""device-chooser: decide on which of the user's machines new agent sessions should run.

Commands:
  probe [--json]              load, memory, agents and tools of every configured machine, right now
  choose --weight W [...]     the decision for a job (or --jobs N equal ones); prints JSON
  remember --key K ...        keep how the user decided, so the same question is not asked again
  decisions [--json]          what is remembered
  forget ID                   drop one
  setup [MACHINE...]          what is still missing before the machines of the config file can be used
        [--link]              link those that hc does not know yet
        [--copy-config]       put this machine's config file on the others (theirs is kept as a .bak file)

`choose` starts nothing. Its `verdict`:
  go     start `assignments` now, with the commands in `start`
  ask    the user must decide (`question`, `options`); `assignments` that need no answer can start now
  wake   the job needs a machine that does not answer but can be woken
  wait   the user decided earlier to wait in this situation

Exit codes: 0 a verdict was printed (setup: all is ready), 1 failure (setup: something is missing), 2 usage or config error.
Python 3.11+, standard library only.
Test mode: DEVICE_CHOOSER_SHIMS=<dir> puts a fake hc first on PATH; DEVICE_CHOOSER_PROBES=<file> replaces the probes
({"<machine>": {facts} or null}); DEVICE_CHOOSER_STATE=<dir> holds the decisions. Each also as EVAL_<name>.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_machines as am  # noqa: E402


def env(name: str) -> str | None:
    return os.environ.get(name) or os.environ.get("EVAL_" + name)


if env("DEVICE_CHOOSER_SHIMS"):
    os.environ["PATH"] = os.path.abspath(env("DEVICE_CHOOSER_SHIMS")) + os.pathsep + os.environ.get("PATH", "")

# What one job is assumed to use: (cores, GB of memory).
COST = {"light": (0.5, 0.5), "normal": (1.0, 1.0), "heavy": (2.0, 2.0)}
MEM_RESERVE_GB = 0.5
MIN_DISK_GB = 3
REMOTE_CONFIG = "~/.config/agent-machines/machines.toml"
REMOTE_DECISIONS = "~/.local/state/device-chooser/decisions.jsonl"
PROBE_TIMEOUT = 15
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def run(cmd: list[str], timeout: int, stdin: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as e:
        return 127, "", str(e)
    except subprocess.TimeoutExpired:
        return 124, "", f"no answer within {timeout} s"


# ---------------------------------------------------------------- facts
def hc_links() -> dict[str, str] | None:
    """hc machine name -> state; None when hc itself does not answer."""
    rc, out, _ = run(["hc", "machine", "--json", "ls"], 20)
    try:
        return {m["name"]: m.get("state", "?") for m in json.loads(out)["machines"]} if rc == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def hc_terminals(label: str | None = None) -> list[dict]:
    """Live terminals of all linked machines: `hc ls` on one machine lists them all."""
    rc, out, _ = run(["hc", "ls", "--json", *(["--label", label] if label else [])], 20)
    try:
        return json.loads(out).get("terminals", []) if rc == 0 else []
    except (ValueError, AttributeError):
        return []


def probe_one(on: str, spec: dict) -> dict:
    """Facts from probe.py run on that machine (piped in: nothing is installed or written there)."""
    argv = ["python3", "-", json.dumps(spec)]
    if on:
        argv = ["hc", "exec", "-i", "--on", on, "--timeout", str(PROBE_TIMEOUT), "--", *argv]
    rc, out, err = run(argv, PROBE_TIMEOUT + 10, (HERE / "probe.py").read_text())
    try:
        if rc == 0:
            return json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pass
    return {"error": (err or out).strip()[:200] or f"exit {rc}"}


def gather(cfg: dict, me: str | None, dirs: dict[str, str], tools: tuple | list = ()) -> dict[str, dict]:
    """Facts for every machine, probed in parallel. An unusable machine has only `down`: hc, unlinked or no-answer."""
    fake = env("DEVICE_CHOOSER_PROBES")
    faked = json.loads(Path(fake).read_text()) if fake else None
    links = hc_links()

    def one(key: str) -> dict:
        on = am.hc_target(cfg, key, me)
        if on and links is None:
            return {"down": "hc", "detail": "hc on this machine does not answer"}
        if on and on not in links:
            return {"down": "unlinked", "detail": f"not in `hc machine ls` as {on!r}"}
        if faked is not None:
            f = faked.get(key)
            return dict(f) if f else {"down": "no-answer", "detail": "connection lost"}
        f = probe_one(on, {"dir": dirs.get(key) or "~", "decisions": REMOTE_DECISIONS if on else None, "tools": list(tools),
                           "config": REMOTE_CONFIG if on else None})
        return {"down": "no-answer", "detail": f["error"]} if "error" in f else f

    keys = list(cfg["machines"])
    with ThreadPoolExecutor(max(1, len(keys))) as ex:
        facts = dict(zip(keys, ex.map(one, keys)))
    by_hc = {am.hc_target(cfg, k, me): k for k in keys}

    def count(terms: list[dict], test) -> dict[str, int]:
        n: dict[str, int] = {}
        for t in terms:
            prefix = t.get("address", "").rpartition("/")[0]
            if prefix in by_hc and test(t):
                n[by_hc[prefix]] = n.get(by_hc[prefix], 0) + 1
        return n

    working = count(hc_terminals(), lambda t: t.get("status") == "working")
    heavy = count(hc_terminals("weight=heavy"), lambda t: True)
    for k, f in facts.items():
        f["working"], f["heavy"] = working.get(k, 0), heavy.get(k, 0)
    return facts


def repo_here(path: str) -> dict:
    """The checkout this job is about: its path here, the same path as seen from another machine, and its state."""
    top = Path(path).expanduser().resolve()

    def git(*a: str) -> str:
        return run(["git", "-C", str(top), *a], 20)[1].strip()

    home = Path.home().resolve()

    def there(p: Path) -> str:
        return f"~/{p.relative_to(home)}" if p.is_relative_to(home) else str(p)

    if not top.is_dir():  # it may still exist on another machine
        return {"here": str(top), "there": there(top), "head": None, "dirty": False, "unknown": False}
    root = git("rev-parse", "--show-toplevel")
    top = Path(root) if root else top
    # A worktree exists only here; other machines have the main checkout.
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    main = Path(common).parent if common.endswith("/.git") else top
    is_repo = any((p / ".git").exists() for p in (top, *top.parents))
    head = git("rev-parse", "HEAD") or None
    return {"here": str(top), "there": there(main), "head": head, "dirty": bool(git("status", "--porcelain")),
            "unknown": is_repo and not head}  # git failed: not the same as "no changes"


# ---------------------------------------------------------------- remembered decisions
def state_file() -> Path:
    d = env("DEVICE_CHOOSER_STATE")
    return (Path(d).resolve() if d else Path.home() / ".local" / "state" / "device-chooser") / "decisions.jsonl"


def read_decisions(lines: list[str]) -> list[dict]:
    got = []
    for ln in lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("at"), (int, float)):
            got.append(d)
    return got


def local_decisions() -> list[dict]:
    try:
        return read_decisions(state_file().read_text().splitlines())
    except OSError:
        return []


def newest(entries: list[dict]) -> dict[str, dict]:
    """id -> its latest entry (a later answer or a `forgotten` mark replaces the earlier one)."""
    out: dict[str, dict] = {}
    for d in entries:
        if d["id"] not in out or d["at"] > out[d["id"]]["at"]:
            out[d["id"]] = d
    return out


def append_decision(d: dict) -> None:
    f = state_file()
    f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as fh:
        fh.write(json.dumps(d, ensure_ascii=False) + "\n")


def merge_decisions(facts: dict[str, dict]) -> dict[str, dict]:
    """Each probe brings that machine's decisions along; keep the ones this machine has not seen."""
    mine = newest(local_decisions())
    theirs = newest([d for f in facts.values() for d in read_decisions(f.pop("decisions", None) or [])])
    for i, d in theirs.items():
        if i not in mine or d["at"] > mine[i]["at"]:
            append_decision(d)
            mine[i] = d
    return {d["key"]: d for d in mine.values() if d.get("key") and not d.get("forgotten")}


def decision_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:8]


# ---------------------------------------------------------------- the decision
def free_slots(f: dict, weight: str) -> int:
    """How many more jobs of this weight the machine can take now, from CPU and memory."""
    cores = f["cores"]
    load = min(f.get("load1") or 0.0, cores)
    busy = f.get("cpu_busy")
    # load lags by a minute and counts waiting I/O, a CPU sample is noisy: take the middle
    used = load if busy is None else (load + busy / 100 * cores) / 2
    cpu, mem = COST[weight]
    slots = (cores - used) / cpu
    if f.get("mem_avail_gb") is not None:
        slots = min(slots, (f["mem_avail_gb"] - MEM_RESERVE_GB) / mem)
    return max(0, math.floor(slots))


def policy(cfg: dict, key: str) -> dict:
    p = dict(cfg["machines"][key].get("choose") or {})
    if p.setdefault("heavy", "ask" if cfg["machines"][key].get("wake") else "yes") not in ("yes", "ask", "no"):
        raise am.ConfigError(f'[machines.{key}.choose] heavy must be "yes", "ask" or "no"')
    if not isinstance(p.setdefault("prefer", 0), int) or isinstance(p["prefer"], bool):
        raise am.ConfigError(f"[machines.{key}.choose] prefer must be a whole number")
    if not isinstance(p.setdefault("has", []), list) or not all(isinstance(x, str) for x in p["has"]):
        raise am.ConfigError(f'[machines.{key}.choose] has must be a list such as ["gpu"]')
    p["has"] = [x.lower() for x in p["has"]]
    for name in ("max_heavy", "max_agents"):
        if name in p and (not isinstance(p[name], int) or isinstance(p[name], bool) or p[name] < 0):
            raise am.ConfigError(f"[machines.{key}.choose] {name} must be a whole number")
    return p


def judge(cfg: dict, key: str, f: dict, job: argparse.Namespace) -> dict:
    """One machine for one job: state is ok, ask (needs the user's yes), full, asleep or no."""
    p = policy(cfg, key)
    m = cfg["machines"][key]
    r = {"machine": key, "here": key == job.me, "slots": 0, "state": "no", "why": [], "prefer": p["prefer"]}
    has_browser = cfg["browser"].get("machine")
    has_browser = "browser" in p["has"] or bool(has_browser) and am.resolve(has_browser, cfg) == key
    no = r["why"]
    if key in job.exclude:
        no.append("excluded")
    if job.weight == "heavy" and p["heavy"] == "no":
        no.append("config: no heavy jobs here")
    if "browser" in job.need and not has_browser:
        no.append("no browser ([browser] machine)")
    if no:
        return r
    needs_yes = [] if key in job.allow or job.weight != "heavy" or p["heavy"] != "ask" else ["heavy-needs-yes"]
    if f.get("down"):
        no.append(f"{f['down']}: {f['detail']}")
        if f["down"] == "no-answer" and m.get("wake"):
            r.update(state="asleep", needs_yes=needs_yes)
        return r
    for n in job.need:
        if n in p["has"]:
            continue
        if n in ("arm64", "x86_64"):
            if f["arch"] != n:
                no.append(f"is {f['arch']}, not {n}")
        elif n in ("macos", "linux"):
            if f["os"] != {"macos": "darwin"}.get(n, n):
                no.append(f"is not {n}")
        elif n != "browser" and n not in f["tools"]:
            no.append(f"{n} not found there (nor in [machines.{key}.choose] has)")
    if job.agent not in f["tools"]:
        no.append(f"{job.agent} not installed")
    d = f.get("dir") or {}
    if not d.get("exists", True) or (r["here"] and job.repo and not Path(job.repo["here"]).is_dir()):
        no.append(f"no folder {job.dirs[key]}")
    elif job.agent == "claude" and not d.get("trusted", True):
        no.append(f"Claude Code was never opened in {job.dirs[key]}: it would stop at the trust question")
    if f.get("disk_free_gb", 99) < MIN_DISK_GB:
        no.append(f"disk almost full ({f['disk_free_gb']} GB free)")
    if no:
        return r
    r["slots"] = free_slots(f, job.weight)
    r["load"] = f"load {f['load1']} on {f['cores']} cores, {f.get('mem_avail_gb')} GB free"
    capped = f.get("critical", False)
    if capped:
        no.append("out of memory or throttled right now")
    caps = [("max_agents", f["working"])]
    if job.weight == "heavy":
        p.setdefault("max_heavy", max(1, f["cores"] // 4))
        caps.append(("max_heavy", f["heavy"]))
        if f.get("on_battery") and key not in job.allow:
            needs_yes.append("on-battery")
    for name, n in caps:
        if name in p:
            r["slots"] = min(r["slots"], max(0, p[name] - n))
            if n >= p[name]:
                capped = True
                no.append(f"{name} {p[name]} reached")
    if capped:
        r["slots"] = 0
    elif not r["slots"]:
        no.append("busy: " + r["load"])
    r["capped"] = capped
    r["needs_yes"] = needs_yes
    r["state"] = "full" if not r["slots"] else "ask" if needs_yes else "ok"
    if job.repo and not r["here"]:
        r["sync"] = sync_note(job.repo, d)
    return r


def sync_note(repo: dict, d: dict) -> str | None:
    if repo["unknown"]:
        return ("git does not work on this checkout, so nobody knows whether the other one has the same code: check for "
                "uncommitted or unpushed changes, or keep the job here")
    if repo["dirty"]:
        return "uncommitted changes here are not there: commit and push them, or keep the job here"
    if repo["head"] and d.get("head") != repo["head"]:
        return (f"its checkout is at {(d.get('head') or 'no commit')[:9]}, this one at {repo['head'][:9]}: push, and tell "
                "the agent which branch or commit to check out")
    if d.get("dirty"):
        return "its checkout has uncommitted changes of its own: tell the agent to use a separate git worktree"
    return None


def remote_session_script() -> str:
    """The remote-session skill's script, wherever that skill is installed; its name when it is not found."""
    tail = Path("scripts/remote-session")
    skill = HERE.parent
    cands = [Path(p).resolve() for p in [env("DEVICE_CHOOSER_REMOTE_SESSION")] if p]
    cands.append(skill.parents[2] / "remote-session/skills/remote-session" / tail)      # a clone
    cands.append(skill.parent / "remote-session" / tail)                                # skills side by side
    try:
        data = json.loads((Path.home() / ".claude/plugins/installed_plugins.json").read_text())["plugins"]
        cands += [Path(e["installPath"]) / "skills/remote-session" / tail
                  for name, es in data.items() if name.split("@")[0] == "remote-session" for e in es]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    if len(skill.parents) > 3:  # Codex: <cache>/<marketplace>/<plugin>/<version>/skills/<skill>
        found = [p for p in skill.parents[3].glob("remote-session/*/skills/remote-session/scripts/remote-session")]
        cands += sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
    return next((str(c) for c in cands if c.is_file()), "remote-session")


def start_command(job: argparse.Namespace, key: str) -> str:
    cmd = [remote_session_script(), "start", key, "<task>", "--name", "<name>", "--cwd", job.dirs[key],
           "--label", f"weight={job.weight}", "--label", "chosen-by=device-chooser"]
    if job.agent != "claude":
        cmd += ["--agent", job.agent]
    if "browser" in job.need:
        cmd.append("--agent-arg=--chrome")
    return " ".join(f'"{c}"' if c.startswith("<") else shlex.quote(c) for c in cmd)


def make_key(job: argparse.Namespace, reason: str) -> str:
    return "|".join([job.kind, job.weight, ",".join(sorted(job.need)) or "-", reason])


def decide(cfg: dict, facts: dict[str, dict], job: argparse.Namespace, remembered: dict[str, dict]) -> dict:
    rows = [judge(cfg, k, f, job) for k, f in facts.items()]
    # The right checkout first, then the user's preference, then here (no transfer), then the most room.
    rows.sort(key=lambda r: (bool(r.get("sync")), -r["prefer"], not r["here"], -r["slots"]))
    left = job.jobs
    assigned: list[dict] = []

    def assign(r: dict, n: int, note: str | None = None) -> None:
        nonlocal left
        left -= n
        notes = [x for x in (note, r.get("sync")) if x]
        assigned.append({"machine": r["machine"], "here": r["here"], "jobs": n, "cwd": job.dirs[r["machine"]],
                         "start": start_command(job, r["machine"]), "notes": notes})

    for r in rows:
        if r["state"] == "ok" and left:
            assign(r, min(left, r["slots"]))
    out: dict = {"verdict": "go", "assignments": assigned, "waiting": 0}

    def done(verdict: str, **more) -> dict:
        out.update(verdict=verdict, waiting=left, **more)
        out["machines"] = [{k: r.get(k) for k in ("machine", "here", "state", "slots", "load", "why", "sync")}
                           for r in rows]
        return out

    if not left:
        return done("go")

    # 1. A machine with room that needs the user's yes.
    asks = [r for r in rows if r["state"] == "ask"]
    for r in sorted(asks, key=lambda r: (-r["prefer"], -r["slots"])):
        key = make_key(job, "+".join(r["needs_yes"]) + ":" + r["machine"])
        known = remembered.get(key)
        if known and known["choice"] == r["machine"]:
            assign(r, min(left, r["slots"]), f"the user allowed this before ({known['id']}): {known['situation']}")
            if not left:
                return done("go", remembered=known["id"])
        elif not known:
            n = min(left, r["slots"])
            why = {"heavy-needs-yes": "heavy work there needs your yes", "on-battery": "it runs on battery"}
            return done("ask", key=key, options=[r["machine"], "wait"],
                        question=f"Run {n} {job.weight} {job.kind} job(s) on {r['machine']} ({r['load']})? "
                                 + " and ".join(why[c] for c in r["needs_yes"]).capitalize() + ".",
                        if_yes=f"choose again with --jobs {left} --allow {r['machine']}, before starting `assignments`"
                        if assigned else f"choose again with --allow {r['machine']}")
        else:
            out["remembered"] = known["id"]  # the user said to wait in this case
    if assigned:
        return done("go")  # the rest waits until one of these ends

    # 2. A machine that sleeps.
    for r in rows:
        if r["state"] == "asleep":
            return done("wake", machine=r["machine"], needs_yes=bool(r["needs_yes"]))

    # 3. Everything that could do it is busy.
    full = [r for r in rows if r["state"] == "full" and not r["capped"]]
    if job.weight == "light" and full:
        r = next((x for x in full if x["here"]), full[0])
        assign(r, left, "busy, but the job is light")
        return done("go")
    if full or any(r["state"] == "full" for r in rows) or out.get("remembered"):
        if out.get("remembered"):
            return done("wait")
        key = make_key(job, "all-busy")
        known = remembered.get(key)
        if known and known["choice"] == "wait":
            return done("wait", remembered=known["id"])
        for r in full:
            allowed = not r["needs_yes"] and known and known["choice"] in (r["machine"], "here" if r["here"] else None)
            if allowed or r["machine"] in job.allow:
                assign(r, 1, "busy, but the user chose it")
                return done("go", **({"remembered": known["id"]} if allowed else {}))
        return done("ask", key=key, options=[*(r["machine"] for r in full), "wait"],
                    question=f"Every machine that can run this {job.weight} {job.kind} job is busy: "
                             + "; ".join(f"{r['machine']}: {', '.join(r['why'])}" for r in rows if r["state"] == "full")
                             + ". Start it anyway, or wait?",
                    if_yes="choose again with --allow <machine>")

    # 4. No machine can.
    return done("ask", key=None, options=[],
                question="No machine can run this: " + "; ".join(f"{r['machine']}: {', '.join(r['why'])}" for r in rows))


# ---------------------------------------------------------------- commands
def cmd_probe(cfg: dict, me: str | None, as_json: bool) -> int:
    facts = gather(cfg, me, {k: m.get("workdir") or "~" for k, m in cfg["machines"].items()})
    merge_decisions(facts)
    if as_json:
        print(json.dumps(facts, indent=2))
        return 0
    for k, f in facts.items():
        name = k + ("*" if k == me else "")
        if f.get("down"):
            print(f"{name:<12} {f['down']}: {f['detail']}{' (can sleep: wake-host)' if cfg['machines'][k].get('wake') else ''}")
            continue
        print(f"{name:<12} {f['os']}/{f['arch']}  load {f['load1']}/{f['cores']} cores  cpu {f.get('cpu_busy')}%  "
              f"mem {f.get('mem_avail_gb')}/{f.get('mem_gb')} GB free  working agents {f['working']}  "
              f"room: {', '.join(f'{free_slots(f, w)} {w}' for w in COST)}{'  ON BATTERY' if f.get('on_battery') else ''}")
    print("* this machine" if me else "this machine is not in the config: add its hostname")
    return 0


def cmd_choose(cfg: dict, me: str | None, a: argparse.Namespace) -> int:
    if not cfg["machines"]:
        raise am.ConfigError(f"no machines configured: describe yours in {am.config_path()} (see references/config.md)")
    if not SLUG.match(a.kind):
        raise am.ConfigError(f"--kind {a.kind!r}: one word of a-z 0-9 -, such as evals, tests or browser")
    if a.jobs < 1:
        raise am.ConfigError("--jobs must be 1 or more")
    a.me = me
    a.need = sorted({n.strip().lower() for n in a.need})
    a.allow = {am.resolve(x, cfg) for x in a.allow}
    a.exclude = {am.resolve(x, cfg) for x in a.exclude}
    a.repo = repo_here(a.repo) if a.repo else None
    a.dirs = {k: (a.repo["here"] if k == me else a.repo["there"]) if a.repo else (m.get("workdir") or "~")
              for k, m in cfg["machines"].items()}
    facts = gather(cfg, me, a.dirs, a.need)
    print(json.dumps(decide(cfg, facts, a, merge_decisions(facts)), indent=2, ensure_ascii=False))
    return 0


def cmd_remember(cfg: dict, a: argparse.Namespace) -> int:
    parts = a.key.split("|")
    if len(parts) != 4 or parts[1] not in COST:
        raise am.ConfigError("--key: copy `key` from the output of `choose`")
    choice = a.choice if a.choice in ("wait", "here") else am.resolve(a.choice, cfg)
    reason, _, about = parts[3].partition(":")
    if about and choice not in (about, "wait"):
        raise am.ConfigError(f"this question was about {about}: --choice is {about} or wait")
    d = {"id": decision_id(a.key), "at": time.time(), "key": a.key, "choice": choice, "situation": a.situation.strip()}
    append_decision(d)
    print(json.dumps(d, ensure_ascii=False))
    return 0


def cmd_decisions(as_json: bool) -> int:
    ds = [d for d in newest(local_decisions()).values() if not d.get("forgotten")]
    if as_json:
        print(json.dumps(ds, indent=2, ensure_ascii=False))
    else:
        for d in ds:
            print(f"{d['id']}  {time.strftime('%Y-%m-%d', time.localtime(d['at']))}  {d['key']}  ->  {d['choice']}  ({d['situation']})")
        print(f"{len(ds)} remembered in {state_file()}")
    return 0


def cmd_forget(i: str) -> int:
    if i not in {k for k, d in newest(local_decisions()).items() if not d.get("forgotten")}:
        print(f"device-chooser: nothing remembered as {i}", file=sys.stderr)
        return 1
    append_decision({"id": i, "at": time.time(), "forgotten": True})
    print(f"forgot {i}")
    return 0


COPY_CONFIG = """
import os, sys, time
p = os.path.expanduser(sys.argv[1])
os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
new = p + ".new"
with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
    f.write(sys.stdin.buffer.read())
if os.path.exists(p):
    os.rename(p, p + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
os.rename(new, p)
"""


def missing_there(cfg: dict, key: str, f: dict, sha: str) -> tuple[list[str], bool]:
    """What stops a linked machine from being used as configured, and whether its config file is another one."""
    m, todo = cfg["machines"][key], []
    host, folder, agent = f.get("hostname"), m.get("workdir") or "~", cfg.get("defaults", {}).get("agent", "claude")
    if host:
        known = am.self_key(cfg, host)
        if known != key:
            todo.append(f'its hostname is {host!r}: set hostnames = ["{host}"]' + (f" (now it counts as {known})" if known else ""))
    if f.get("python") and tuple(f["python"]) < (3, 11):
        todo.append(f"python3 there is {'.'.join(map(str, f['python']))}: the skills need 3.11 to run there")
    if agent not in f["tools"]:
        todo.append(f"{agent} not installed")
    if not f["dir"].get("exists", True):
        todo.append(f"no folder {folder}: make it, or set another workdir")
    elif agent == "claude" and not f["dir"].get("trusted", True):
        todo.append(f"open claude once in {folder} there and accept its trust question")
    other = "config_sha" in f and f["config_sha"] != sha
    return todo, other


def cmd_setup(cfg: dict, me: str | None, a: argparse.Namespace) -> int:
    if not cfg["machines"]:
        raise am.ConfigError(f"no machines configured: describe yours in {am.config_path()} (see references/config.md)")
    keys = list(dict.fromkeys(am.resolve(x, cfg) for x in a.machines)) or list(cfg["machines"])
    text = am.config_path().read_text()
    sha = hashlib.sha256(text.encode()).hexdigest()
    ready = True

    def say(key: str, state: str, todo: list[str] = ()) -> None:
        nonlocal ready
        ready = ready and not todo
        print(f"{key + ('*' if key == me else ''):<12} {state}")
        for t in todo:
            print(f"{'':<12} - {t}")

    if me is None:
        ready = False
        print(f"This machine ({socket.gethostname()}) is not in {am.config_path()}: add that name to its hostnames.")
    links = hc_links()
    if links is None:
        print("hc on this machine does not answer (`hc server status`), so the other machines cannot be checked.")
        return 1
    failed: dict[str, str] = {}
    for key in keys:
        on = am.hc_target(cfg, key, me)
        if on and on not in links and a.link:
            rc, out, err = run(["hc", "machine", "add", cfg["machines"][key]["ssh"], "--name", on, "--install"], 180)
            if rc:
                failed[key] = (err or out).strip()[:300] or f"exit {rc}"
            else:
                print(f"{key:<12} linked in hc")
    some = {**cfg, "machines": {k: cfg["machines"][k] for k in keys}}
    facts = gather(some, me, {k: m.get("workdir") or "~" for k, m in some["machines"].items()})
    for key, f in facts.items():
        on = am.hc_target(cfg, key, me)
        if f.get("down") == "unlinked":
            ssh = cfg["machines"][key]["ssh"]
            say(key, "not linked in hc", [
                f"linking failed: {failed[key]}. Does `ssh {ssh} true` work without a question?" if key in failed else
                f"run this again with --link (it runs `hc machine add {ssh} --name {on} --install`)"])
            continue
        if f.get("down"):
            say(key, f"{f['down']}: {f['detail']}",
                ["wake it with wake-host, then run this again" if cfg["machines"][key].get("wake") else "check that it is on"])
            continue
        todo, other = missing_there(cfg, key, f, sha)
        hint = ""
        if on and other and a.copy_config:
            rc, out, err = run(["hc", "exec", "-i", "--on", on, "--", "python3", "-c", COPY_CONFIG, REMOTE_CONFIG], 60, text)
            if rc:
                todo.append(f"copying the config failed: {(err or out).strip()[:200] or rc}")
            else:
                print(f"{key:<12} config file copied")
        elif on and other:
            # Not needed to run agents there, only to start some from there.
            hint = ("its config file differs from the one here" if f["config_sha"] else
                    "it has no config file, so it cannot give orders itself") + f": setup {key} --copy-config puts this one there"
        say(key, "ready" if not todo else "not ready", todo)
        if hint:
            print(f"{'':<12} ({hint})")
    return 0 if ready else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="device-chooser", description="Decide on which machine new agent sessions run.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe").add_argument("--json", action="store_true")
    c = sub.add_parser("choose")
    c.add_argument("--weight", required=True, choices=tuple(COST))
    c.add_argument("--kind", default="work", help="one word for the sort of job: evals, tests, browser, research, ...")
    c.add_argument("--jobs", type=int, default=1, help="how many equal jobs (default 1)")
    c.add_argument("--need", action="append", default=[],
                   help="browser, arm64, x86_64, macos, linux, or a tool such as docker (repeatable)")
    c.add_argument("--repo", help="the folder here that the job works in; other machines need it at the same path")
    c.add_argument("--agent", default=None, help="claude (default) or codex")
    c.add_argument("--allow", action="append", default=[], help="a machine the user said yes to in this conversation")
    c.add_argument("--exclude", action="append", default=[], help="a machine not to use")
    r = sub.add_parser("remember")
    r.add_argument("--key", required=True, help="`key` from the output of choose")
    r.add_argument("--choice", required=True, help="a machine, here or wait")
    r.add_argument("--situation", required=True, help="one line: what was asked and what the user decided")
    sub.add_parser("decisions").add_argument("--json", action="store_true")
    sub.add_parser("forget").add_argument("id")
    s = sub.add_parser("setup")
    s.add_argument("machines", nargs="*", help="default: all machines of the config file")
    s.add_argument("--link", action="store_true", help="link machines that hc does not know yet, by their ssh or address")
    s.add_argument("--copy-config", action="store_true", help="put this config file on the other machines")
    a = ap.parse_args(argv)
    try:
        cfg = am.load()
        me = am.self_key(cfg)
        if a.cmd == "probe":
            return cmd_probe(cfg, me, a.json)
        if a.cmd == "choose":
            a.agent = a.agent or cfg.get("defaults", {}).get("agent", "claude")
            return cmd_choose(cfg, me, a)
        if a.cmd == "remember":
            return cmd_remember(cfg, a)
        if a.cmd == "setup":
            return cmd_setup(cfg, me, a)
        return cmd_decisions(a.json) if a.cmd == "decisions" else cmd_forget(a.id)
    except am.ConfigError as e:
        print(f"device-chooser: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
