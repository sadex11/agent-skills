"""agent_machines: the shared machines config of the move-session, remote-session, wake-host and mac-browser skills.

Each of those skills carries an identical copy of this file (skills stay self-contained); tools/check.sh in the
source repo fails when the copies differ.

Config: ~/.config/agent-machines/machines.toml, or the path in $AGENT_MACHINES_CONFIG. Tables in the file are merged
over the built-in defaults below, key by key. No machine is built in: the file names them all. Python 3.11+ (tomllib), standard library only.

    [machines.<key>]          one per machine
    hc = "pi"                 its name in `hc machine ls` (how other machines reach it)
    ssh = "pi"                ssh alias (default: the hc name); move-session copies files over it
    hostnames = ["raspi"]     what `hostname` prints there (finds "this machine")
    aliases = ["rpi"]         other words the user may use for it
    workdir = "~/projects"    default folder for sessions started there
    wake = "mac"              key of a [wake.<key>] table when the machine sleeps

    [agents.<name>]           how to start an agent CLI
    argv = ["claude"]
    model_flag = "--model"

    [wake.<key>]              read by wake-host; see its SKILL.md
    [browser]                 read by mac-browser; see its SKILL.md
"""
from __future__ import annotations

import copy
import os
import socket
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

CONFIG_ENV = "AGENT_MACHINES_CONFIG"

DEFAULTS = {
    "machines": {},
    "agents": {
        "claude": {"argv": ["claude"], "model_flag": "--model"},
        "codex": {"argv": ["codex"], "model_flag": "-m"},
    },
    "wake": {},
    "browser": {},
}


class ConfigError(Exception):
    pass


def config_path() -> Path:
    p = os.environ.get(CONFIG_ENV) or os.environ.get("EVAL_" + CONFIG_ENV)  # EVAL_*: `claude plugin eval` passes only those
    return Path(p).resolve() if p else Path.home() / ".config" / "agent-machines" / "machines.toml"


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(path: Path | None = None) -> dict:
    """Built-in defaults merged with the config file (if it exists). Raises ConfigError on a bad file."""
    cfg = copy.deepcopy(DEFAULTS)
    p = Path(path) if path else config_path()
    if p.is_file():
        if tomllib is None:
            raise ConfigError(f"{p}: reading TOML needs Python 3.11+")
        try:
            data = tomllib.loads(p.read_text())
        except (OSError, ValueError) as e:
            raise ConfigError(f"{p}: {e}") from e
        _merge(cfg, data)
    for key, m in cfg["machines"].items():
        m.setdefault("hc", key)
        m.setdefault("ssh", m["hc"] or key)
        m.setdefault("aliases", [])
        m.setdefault("hostnames", [])
    return cfg


def resolve(spec: str, cfg: dict) -> str:
    """Map what the user said (mac, devbox, pi, ...) to a machine key. Raises ConfigError."""
    s = (spec or "").strip().lower()
    if not s:
        raise ConfigError("no machine given")
    for key, m in cfg["machines"].items():
        names = [key.lower(), str(m.get("hc", "")).lower()]
        names += [str(a).lower() for a in m.get("aliases", [])] + [str(h).lower() for h in m.get("hostnames", [])]
        if s in names:
            return key
    if not cfg["machines"]:
        raise ConfigError(f"no machines configured: describe yours in {config_path()} (see references/config.md)")
    raise ConfigError(f"unknown machine {spec!r}; known: {', '.join(sorted(cfg['machines']))}. "
                      f"Add a [machines.<key>] table to {config_path()} to use another one.")


def self_key(cfg: dict, hostname: str | None = None) -> str | None:
    """The key of the machine this runs on, from `hostname`; $AGENT_MACHINES_SELF overrides."""
    forced = os.environ.get("AGENT_MACHINES_SELF") or os.environ.get("EVAL_AGENT_MACHINES_SELF")
    if forced:
        return forced
    hn = (hostname or socket.gethostname()).lower()
    short = hn.split(".")[0]
    for key, m in cfg["machines"].items():
        names = [str(h).lower() for h in m.get("hostnames", [])]
        if hn in names or short in names or short == key.lower():
            return key
    return None


def hc_target(cfg: dict, key: str, me: str | None) -> str:
    """The value for `hc ... --on`: empty when the machine is this one."""
    return "" if key == me else str(cfg["machines"][key].get("hc") or key)
