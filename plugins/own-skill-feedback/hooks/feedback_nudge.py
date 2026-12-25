#!/usr/bin/env python3
"""Stop hook of the own-skill-feedback plugin (Claude Code only).

At the end of a turn it looks through the session transcript for the user's own skills (those of one
marketplace) that were used. For each such skill it blocks the stop once per session and asks the agent to look back:
did the skill itself have a defect? If so the agent uses the own-skill-feedback skill; if not, it just ends the turn.

Never blocks twice in a row (stop_hook_active), never about own-skill-feedback itself, never for skills it already
recorded feedback for. AGENT_SKILLS_FEEDBACK=off turns it off. Errors are swallowed: a broken hook must not trap a session.
It does nothing until a skills repo is configured ($AGENT_SKILLS_FEEDBACK_REPO, or `repo` in
~/.config/agent-skills-feedback/config.toml): without one there is nowhere to record feedback.
Own skills: $AGENT_SKILLS_FEEDBACK_SKILLS (comma list) or the skills of one marketplace: $AGENT_SKILLS_FEEDBACK_MARKETPLACE, else
`marketplace` in that file, else sadex11. It is found through ~/.claude/plugins/known_marketplaces.json or the checkout this plugin runs from.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

SELF = "own-skill-feedback"
CMD_RE = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")


def config() -> dict:
    p = Path(os.environ.get("AGENT_SKILLS_FEEDBACK_CONFIG") or Path.home() / ".config" / "agent-skills-feedback" / "config.toml")
    try:
        return tomllib.loads(p.read_text()) if tomllib else {}
    except (OSError, ValueError):
        return {}


def marketplace_roots() -> list[Path]:
    roots = []
    name = os.environ.get("AGENT_SKILLS_FEEDBACK_MARKETPLACE") or config().get("marketplace") or "sadex11"
    known = Path.home() / ".claude" / "plugins" / "known_marketplaces.json"
    try:
        loc = (json.loads(known.read_text()).get(name) or {}).get("installLocation")
        if loc:
            roots.append(Path(loc))
    except (OSError, ValueError):
        pass
    here = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
    for p in [here, *here.parents]:
        mf = p / ".claude-plugin" / "marketplace.json"
        if mf.is_file():
            try:
                if json.loads(mf.read_text()).get("name") == name:
                    roots.append(p)
                    break
            except (OSError, ValueError):
                pass
    return roots


def own_skills() -> set[str]:
    env = os.environ.get("AGENT_SKILLS_FEEDBACK_SKILLS")
    if env:
        return {s.strip() for s in env.split(",") if s.strip()}
    names: set[str] = set()
    for root in marketplace_roots():
        try:
            plugins = json.loads((root / ".claude-plugin" / "marketplace.json").read_text()).get("plugins", [])
        except (OSError, ValueError):
            continue
        for p in plugins:
            src = p.get("source")
            src = src if isinstance(src, str) else (src or {}).get("path", "")
            names.add(p.get("name", ""))
            for sk in (root / src / "skills").glob("*/SKILL.md"):
                names.add(sk.parent.name)
    names.discard("")
    return names


def used_skills(transcript: Path, own: set[str]) -> tuple[list[str], set[str]]:
    """Own skills used in this session (in order), and skills that already got feedback recorded."""
    used: list[str] = []
    done: set[str] = set()
    with open(transcript, errors="ignore") as f:
        for line in f:
            if '"Skill"' not in line and "<command-name>" not in line and "own-skill-feedback" not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            if d.get("type") == "assistant" and isinstance(content, list):
                for c in content:
                    if not isinstance(c, dict) or c.get("type") != "tool_use":
                        continue
                    inp = c.get("input") or {}
                    if c.get("name") == "Skill":
                        _add(str(inp.get("skill", "")), own, used)
                    elif c.get("name") == "Bash" and "own-skill-feedback" in str(inp.get("command", "")):
                        m = re.search(r"--skill[ =]['\"]?([\w:.-]+)", str(inp.get("command", "")))
                        if m:
                            done.add(m.group(1).split(":")[-1])
            elif d.get("type") == "user":
                text = content if isinstance(content, str) else json.dumps(content)
                for m in CMD_RE.findall(text or ""):
                    _add(m, own, used)
    return used, done


def _add(name: str, own: set[str], used: list[str]) -> None:
    parts = [p for p in name.split(":") if p]
    hit = next((p for p in reversed(parts) if p in own), None)
    if hit and hit != SELF and hit not in used:
        used.append(hit)


def main() -> int:
    if os.environ.get("AGENT_SKILLS_FEEDBACK", "").lower() in ("off", "0", "false", "no"):
        return 0
    if not (os.environ.get("AGENT_SKILLS_FEEDBACK_REPO") or os.environ.get("EVAL_AGENT_SKILLS_FEEDBACK_REPO") or config().get("repo")):
        return 0
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if data.get("stop_hook_active"):
        return 0
    transcript = Path(data.get("transcript_path") or "")
    if not transcript.is_file():
        return 0
    own = own_skills()
    if not own:
        return 0
    used, done = used_skills(transcript, own)
    sid = hashlib.sha256(str(data.get("session_id", transcript)).encode()).hexdigest()[:12]
    state = Path(os.environ.get("AGENT_SKILLS_FEEDBACK_STATE") or Path.home() / ".cache" / "agent-skills-feedback") / "nudged"
    state.mkdir(parents=True, exist_ok=True)
    sf = state / f"{sid}.json"
    try:
        nudged = set(json.loads(sf.read_text()))
    except (OSError, ValueError):
        nudged = set()
    todo = [s for s in used if s not in nudged and s not in done]
    if not todo:
        return 0
    sf.write_text(json.dumps(sorted(nudged | set(todo))))
    names = ", ".join(todo)
    reason = (
        f"own-skill-feedback check (once per skill and session): this session used your own skill(s) {names}. "
        "Look back at how they did, briefly and honestly. Record feedback only if the skill itself was at fault: "
        "a bundled script or documented command failed (script); the skill said something wrong or out of date "
        "(stale); the user corrected you about something the skill told you (correction); or you had to improvise "
        "because the skill did not cover the case (gap). Your own mistakes, outages and missing credentials do not "
        "count. If one applies, use the own-skill-feedback skill now (it records it and asks the user: fix now or "
        "later). If none applies, end your turn with no further output."
    )
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - a broken hook must never trap the session
        sys.exit(0)
