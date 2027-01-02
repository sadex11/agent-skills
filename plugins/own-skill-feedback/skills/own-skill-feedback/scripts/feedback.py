#!/usr/bin/env python3
"""own-skill-feedback: record a problem with one of the user's own skills as a GitHub issue (the ledger), and track
whether it gets fixed now or later.

Commands (all print JSON on stdout):
  record --skill S --kind K --signature SIG --summary TEXT [--evidence TEXT] [--suggestion TEXT] [--version V]
         [--resolution TEXT]   (kind decision only, required there)
         one issue per (skill, signature): creates it, or comments on the open one, or reopens a closed one
  later N [--note TEXT]      mark issue N to be fixed later (label fix-later + comment)
  now N [--note TEXT]        note that a fix started now (comment, label fix-later removed)
  brief N                    print a self-contained brief for a fix session
  list [--skill S] [--state open|closed|all]
  where                      the ledger repo and the local checkout used for fixes

Kinds: script (a bundled script or documented command failed), stale (the skill said something wrong or outdated),
correction (the user corrected the agent about what the skill told it), gap (the agent had to improvise),
decision (no defect: the skill left a choice to the user; --resolution says how they decided).

Repo: $AGENT_SKILLS_FEEDBACK_REPO, else `repo` in ~/.config/agent-skills-feedback/config.toml. There is no default.
Checkout: $AGENT_SKILLS_FEEDBACK_CHECKOUT, else `checkout` in that file. Writes go through the `gh` login (GH_TOKEN / GITHUB_TOKEN are removed from its
environment on purpose, so a read-only token in the environment is never used for them).
Privacy: gh() masks secrets, this computer's name, IP and email addresses and home folders in everything it sends.
Test mode: AGENT_SKILLS_FEEDBACK_SHIMS=<dir> puts a fake gh first on PATH.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None

_SHIMS = os.environ.get("AGENT_SKILLS_FEEDBACK_SHIMS") or os.environ.get("EVAL_AGENT_SKILLS_FEEDBACK_SHIMS")
if _SHIMS:
    os.environ["PATH"] = os.path.abspath(_SHIMS) + os.pathsep + os.environ.get("PATH", "")

KINDS = ("script", "stale", "correction", "gap", "decision")
LABELS = {
    "skill-feedback": ("5319e7", "Problem with one of our own skills, found while using it"),
    "fix-later": ("fbca04", "own-skill-feedback: the user chose to fix it later"),
}
SECRET_PATTERNS = [
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "<github-token>"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})"), "<secret>"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 <redacted>"),
    (re.compile(r"\b([a-z][a-z0-9+.-]*://[^\s:/@]*):[^\s/@]+@"), r"\1:<redacted>@"),
    (re.compile(r"""(?i)\b(password|passwd|token|secret|api[_-]?key)(["']?\s*[=:]\s*)(?!["']?(?:bearer|basic) )("[^"]*"|'[^']*'|\S+)"""),
     r"\1\2<redacted>"),
    (re.compile(r"\b([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b"), "<mac-address>"),
]
PRIVATE_PATTERNS = [
    (re.compile(r"""(?:/Users|(?<![\w.-])/home)/(?!Shared\b|linuxbrew\b)[^/\s"'`<>:,;()\[\]{}|\\]+"""), "~"),
    (re.compile(r"(?<=/)-(?:Users|home)-[^-/\s]+"), "~"),  # ~/.claude/projects/-Users-<name>-...
    # Kept: git@host:owner/repo and the example domains.
    (re.compile(r"(?i)(?<![\w.+%-])(?!git@)[\w.+%-]+@(?!(?:[a-z0-9-]+\.)*example\.(?:com|org|net|invalid)\b)"
                r"(?:[a-z0-9-]+\.)+[a-z]{2,}\b"), "<email>"),
    (re.compile(r"(?i)(?<![\w.-])(?:[a-z0-9_-]+\.)+ts\.net\b"), "<host>"),  # tailnet names
]
IPV6 = re.compile(r"(?<![\w:])\w*(?::\w*){2,}(?:(?:\.\d+){3})?")
IPV4 = re.compile(r"(?<![\d.])(?<!\bv)\d{1,3}(?:\.\d{1,3}){3}(?!\.?\d)")
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")]
SENT_TEXT = ("--title", "--label", "--add-label", "--description", "create")  # the gh argument after these is text we send


# ---------------------------------------------------------------- config and helpers
def config() -> dict:
    p = Path(os.environ.get("AGENT_SKILLS_FEEDBACK_CONFIG") or Path.home() / ".config" / "agent-skills-feedback" / "config.toml")
    if p.is_file() and tomllib:
        try:
            return tomllib.loads(p.read_text())
        except ValueError as e:
            print(f"own-skill-feedback: ignoring {p}: {e}", file=sys.stderr)
    return {}


def repo() -> str:
    r = (os.environ.get("AGENT_SKILLS_FEEDBACK_REPO") or os.environ.get("EVAL_AGENT_SKILLS_FEEDBACK_REPO")
         or config().get("repo"))
    if not r:
        raise RuntimeError('no skills repo configured: set repo = "owner/name" in '
                           "~/.config/agent-skills-feedback/config.toml, or $AGENT_SKILLS_FEEDBACK_REPO")
    return r


def checkout() -> str | None:
    cands = [os.environ.get("AGENT_SKILLS_FEEDBACK_CHECKOUT"), config().get("checkout")]
    for c in cands:
        if c and (Path(os.path.expanduser(c)) / ".git").exists():
            return str(Path(os.path.expanduser(c)))
    return None


def _mask_ip(text: str) -> str:
    """The text if it is no IP address, or one that tells nothing (loopback, documentation range); else <ip>."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return text
    return text if ip.is_loopback or ip.is_unspecified or any(ip in net for net in DOC_NETS) else "<ip>"


def _mask_ipv6(m: re.Match) -> str:
    """A token with two or more colons: an address, perhaps as `word:<address>` or with a colon after it."""
    token = m[0]
    tail = ":" if token.endswith(":") and not token.endswith("::") else ""
    token = token[:len(token) - len(tail)]
    try:
        ipaddress.ip_address(token)
    except ValueError:
        word, _, rest = token.partition(":")
        return f"{word}:{_mask_ip(rest)}{tail}"
    return _mask_ip(token) + tail


def _mask_host(text: str) -> str:
    full = socket.gethostname()
    for name in (full, full.split(".")[0]):
        if not name or name.lower().startswith("localhost"):
            continue
        # A plain word counts only on its own: on a computer named `mac`, the skill mac-browser keeps its name.
        edge = "A-Za-z0-9" if re.search(r"[-\d]", name) else r"\w-"
        text = re.sub(rf"(?i)(?<![{edge}]){re.escape(name)}(?:\.(?:local|lan|home|internal))?(?![{edge}])", "<host>", text)
    return text


def redact(text: str) -> str:
    """Mask secrets and what identifies the user or their computers. Masking twice changes nothing more."""
    text = IPV6.sub(_mask_ipv6, text or "")  # before the MAC address pattern, which matches inside an IPv6 address
    for pat, rep in SECRET_PATTERNS:
        text = pat.sub(rep, text)
    home = str(Path.home())
    if len(home) > 1:
        text = re.sub(rf"{re.escape(home)}(?![\w.-])", "~", text)
    for pat, rep in PRIVATE_PATTERNS:
        text = pat.sub(rep, text)
    text = IPV4.sub(lambda m: _mask_ip(m[0]), _mask_host(text))
    return re.sub(r"(?<![\w.+-])[\w.+-]+@(?=<(?:host|ip)>)", "<user>@", text)


def normalise(sig: str) -> str:
    return re.sub(r"\s+", " ", (sig or "").strip().lower())[:200]


def key_of(skill: str, sig: str) -> str:
    return "fb" + hashlib.sha256(f"{skill}\n{normalise(sig)}".encode()).hexdigest()[:12]


def gh(args: list[str], input_text: str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    # The last point before GitHub: whatever a command forgot to mask is masked here.
    args = [redact(a) if i and args[i - 1] in SENT_TEXT else a for i, a in enumerate(args)]
    input_text = redact(input_text) if input_text else input_text
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout, input=input_text, env=env)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "gh not found: install the GitHub CLI and log in (gh auth login)"
    except subprocess.TimeoutExpired:
        return 124, "", f"gh timed out after {timeout}s"


def gh_ok(args: list[str], input_text: str | None = None) -> str:
    rc, out, err = gh(args, input_text)
    if rc != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed ({rc}): {(err or out).strip()[:400]}")
    return out


def installed_version(skill: str) -> str:
    """Version of the plugin that holds this skill, from Claude Code's installed_plugins.json (best effort)."""
    p = Path.home() / ".claude" / "plugins" / "installed_plugins.json"
    try:
        data = json.loads(p.read_text()).get("plugins", {})
    except (OSError, ValueError):
        return ""
    for name, entries in data.items():
        for e in entries if isinstance(entries, list) else [entries]:
            path = Path(e.get("installPath", ""))
            if name.split("@")[0] == skill or (path / "skills" / skill).is_dir():
                return str(e.get("version", ""))
    return ""


def ensure_labels(names: list[str]) -> None:
    for n in names:
        color, desc = LABELS.get(n, ("c5def5" if n.startswith("skill:") else "ededed", "own-skill-feedback"))
        gh(["label", "create", n, "--repo", repo(), "--color", color, "--description", desc, "--force"])


def out(obj: dict) -> int:
    print(json.dumps(obj, indent=2))
    return 0


# ---------------------------------------------------------------- commands
def cache_file() -> Path:
    return Path(os.environ.get("AGENT_SKILLS_FEEDBACK_STATE") or Path.home() / ".cache" / "agent-skills-feedback") / "keys.json"


def cache_get(key: str) -> int | None:
    try:
        return json.loads(cache_file().read_text()).get(f"{repo()}#{key}")
    except (OSError, ValueError):
        return None


def cache_put(key: str, number: int) -> None:
    f = cache_file()
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        data = {}
    data[f"{repo()}#{key}"] = number
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=1))


def find_existing(skill: str, key: str) -> dict | None:
    """The issue that carries this feedback key, if any: the local cache, then the REST issue list, then the issue
    numbers just past the newest one listed (every list API, `gh issue list` too, misses issues created seconds
    ago; fetching one issue by number does not)."""
    known = cache_get(key)
    if known:
        rc, raw, _ = gh(["issue", "view", str(known), "--repo", repo(), "--json", "number,state,url,body"])
        if rc == 0:
            it = json.loads(raw)
            if key in (it.get("body") or ""):
                return it
    raw = gh_ok(["api", "-X", "GET", f"repos/{repo()}/issues", "-f", "state=all", "-f", "per_page=100",
                 "-f", "sort=created", "--paginate", "--jq",
                 ".[] | {number, state, url: .html_url, body, labels: [.labels[].name]}"])
    top = 0
    for line in raw.splitlines():
        try:
            it = json.loads(line)
        except ValueError:
            continue
        top = max(top, int(it["number"]))
        if f"skill:{skill}" in it.get("labels", []) and key in (it.get("body") or ""):
            cache_put(key, int(it["number"]))
            return it
    # Lists lag behind new issues by seconds to a minute; a single issue by number does not. Probe past the top.
    for n in range(top + 1, top + 11):
        rc, raw, _ = gh(["api", f"repos/{repo()}/issues/{n}", "--jq", "{number, state, url: .html_url, body}"])
        if rc != 0:
            break
        it = json.loads(raw)
        if key in (it.get("body") or ""):
            cache_put(key, n)
            return it
    return None


def cmd_record(a) -> int:
    if a.kind not in KINDS:
        print(f"own-skill-feedback: --kind must be one of {', '.join(KINDS)}", file=sys.stderr)
        return 2
    if (a.kind == "decision") != bool(a.resolution):
        print("own-skill-feedback: --resolution goes with --kind decision, and that kind needs it", file=sys.stderr)
        return 2
    skill = redact(a.skill.split(":")[-1].strip())
    signature = redact(a.signature.strip())
    key = key_of(skill, signature)  # of the masked text: the key is public, and a hash of an address can be guessed
    version = a.version or installed_version(skill) or "unknown"
    system = f"{platform.system()}/{platform.machine()}"
    when = time.strftime("%Y-%m-%d %H:%M %Z")
    summary, evidence, suggestion = redact(a.summary), redact(a.evidence or ""), redact(a.suggestion or "")
    decided = f"\n## How the user decided\n{redact(a.resolution)}\n" if a.resolution else ""
    existing = find_existing(skill, key)
    if existing:
        n = str(existing["number"])
        reopened = existing["state"].upper() == "CLOSED"
        head = "Recurred after it was closed" if reopened else "Seen again"
        body = f"**{head}** {when} on {system}, version {version}.\n\n{summary}\n{decided}"
        if evidence:
            body += f"\n<details><summary>Evidence</summary>\n\n```\n{evidence[:6000]}\n```\n</details>\n"
        if reopened:
            gh_ok(["issue", "reopen", n, "--repo", repo()])
        gh_ok(["issue", "comment", n, "--repo", repo(), "--body-file", "-"], body)
        return out({"action": "reopened" if reopened else "commented", "issue": int(n), "url": existing["url"],
                    "key": key})
    title = f"[{skill}] {a.kind}: {signature[:90]}"
    body = (f"**Skill:** `{skill}` (version {version})\n**Kind:** {a.kind}\n**Seen:** {when} on {system}\n\n"
            f"## {'Situation' if decided else 'What happened'}\n{summary}\n{decided}")
    if evidence:
        body += f"\n## Evidence\n```\n{evidence[:6000]}\n```\n"
    if suggestion:
        body += f"\n## Suggested change\n{suggestion}\n"
    body += f"\n---\nRecorded by own-skill-feedback. Feedback key: {key}\n"
    labels = ["skill-feedback", f"skill:{skill}", f"kind:{a.kind}"]
    ensure_labels(labels)
    args = ["issue", "create", "--repo", repo(), "--title", title, "--body-file", "-"]
    for lab in labels:
        args += ["--label", lab]
    url = gh_ok(args, body).strip().splitlines()[-1]
    m = re.search(r"/issues/(\d+)", url)
    if m:
        cache_put(key, int(m.group(1)))
    return out({"action": "created", "issue": int(m.group(1)) if m else None, "url": url, "key": key})


def cmd_later(a) -> int:
    ensure_labels(["fix-later"])
    gh_ok(["issue", "edit", str(a.number), "--repo", repo(), "--add-label", "fix-later"])
    note = f"\n\n{redact(a.note)}" if a.note else ""
    gh_ok(["issue", "comment", str(a.number), "--repo", repo(), "--body-file", "-"],
          f"The user chose to fix this **later**.{note}")
    return out({"action": "later", "issue": a.number})


def cmd_now(a) -> int:
    gh(["issue", "edit", str(a.number), "--repo", repo(), "--remove-label", "fix-later"])
    note = f"\n\n{redact(a.note)}" if a.note else ""
    gh_ok(["issue", "comment", str(a.number), "--repo", repo(), "--body-file", "-"],
          f"The user chose to fix this **now**; a fix started {time.strftime('%Y-%m-%d %H:%M %Z')}.{note}")
    return out({"action": "now", "issue": a.number})


def cmd_brief(a) -> int:
    raw = gh_ok(["issue", "view", str(a.number), "--repo", repo(), "--json", "number,title,body,url,labels"])
    it = json.loads(raw)
    skill = next((lab["name"][6:] for lab in it.get("labels", []) if lab["name"].startswith("skill:")), "?")
    brief = f"""Fix own-skill-feedback issue #{it['number']} in {repo()}: {it['title']}
{it['url']}

{it.get('body', '').strip()}

How to fix (the user chose "fix now"):
1. Work in a new branch `fix/{skill}-{it['number']}` from an up-to-date main (a git worktree if the checkout has
   uncommitted changes). Read the repo's AGENTS.md first.
2. Check the claim first: reproduce or confirm it from the skill's files. If the skill is right after all, comment on
   the issue why and stop.
3. Make the smallest change that fixes it, in plugins/*/{skill}/. Add or update a unit test when a script changed,
   and an eval case under the plugin's evals/ when the agent's behaviour should change.
4. Bump the plugin version (patch) in both .claude-plugin/plugin.json and plugin.json.
5. Run tools/check.sh. Commit, push the branch, open a PR whose body says "Fixes {repo()}#{it['number']}". Never merge it.
6. Report the PR link.
"""
    return out({"issue": it["number"], "skill": skill, "checkout": checkout(), "brief": brief})


def cmd_list(a) -> int:
    args = ["issue", "list", "--repo", repo(), "--label", "skill-feedback", "--state", a.state, "--limit", "100",
            "--json", "number,title,state,labels,updatedAt,url"]
    if a.skill:
        args += ["--label", f"skill:{a.skill}"]
    items = json.loads(gh_ok(args) or "[]")
    for it in items:
        it["labels"] = [lab["name"] for lab in it.get("labels", [])]
    return out({"repo": repo(), "issues": items})


def cmd_where(_a) -> int:
    return out({"repo": repo(), "checkout": checkout()})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="own-skill-feedback", description="GitHub-issue ledger for skill problems.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--skill", required=True)
    r.add_argument("--kind", required=True, choices=KINDS)
    r.add_argument("--signature", required=True, help="short, stable description of the defect (dedup key)")
    r.add_argument("--summary", required=True)
    r.add_argument("--evidence")
    r.add_argument("--suggestion")
    r.add_argument("--version")
    r.add_argument("--resolution", help="kind decision: how the user decided")
    for name in ("later", "now"):
        p = sub.add_parser(name)
        p.add_argument("number", type=int)
        p.add_argument("--note")
    sub.add_parser("brief").add_argument("number", type=int)
    li = sub.add_parser("list")
    li.add_argument("--skill")
    li.add_argument("--state", default="open", choices=("open", "closed", "all"))
    sub.add_parser("where")
    a = ap.parse_args(argv)
    try:
        return {"record": cmd_record, "later": cmd_later, "now": cmd_now, "brief": cmd_brief, "list": cmd_list,
                "where": cmd_where}[a.cmd](a)
    except RuntimeError as e:
        print(f"own-skill-feedback: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
