"""Facts about the machine this runs on, as one JSON line. device_chooser.py pipes this file to `python3 -` on every
machine through hc, so it must stay a single file, standard library only, and must not write anything.

argv[1]: JSON {"dir": folder the agent would work in, "decisions": path of the decisions file, "tools": more tools to look
for, "config": path of the machines file, for its checksum}
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess as sp
import sys
import time

TOOLS = "claude codex hc git gh node uv docker rsync".split()


def run(*a):
    try:
        return sp.run(a, capture_output=True, text=True, timeout=8).stdout
    except (OSError, sp.SubprocessError):
        return ""


def rd(p):
    try:
        with open(p) as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def num(pat, s):
    m = re.search(pat, s)
    return float(m[1]) if m else None


def cpu_times():
    return [int(x) for x in rd("/proc/stat").split("\n")[0].split()[1:9]]


def load_facts():
    n = os.cpu_count() or 1
    load = os.getloadavg()
    o = {"os": sys.platform, "arch": {"aarch64": "arm64", "amd64": "x86_64"}.get(os.uname().machine, os.uname().machine),
         "cores": n, "load1": round(load[0], 2), "load5": round(load[1], 2)}
    if sys.platform == "darwin":
        total = int(run("sysctl", "-n", "hw.memsize") or 0) / 2**30
        free = num(r"percentage: (\d+)", run("memory_pressure", "-Q"))
        batt = run("pmset", "-g", "batt")
        idle = re.findall(r"([\d.]+)% idle", run("top", "-l", "2", "-n", "0", "-s", "1"))
        o.update(mem_gb=round(total, 1), mem_avail_gb=None if free is None else round(total * free / 100, 1),
                 cpu_busy=round(100 - float(idle[-1])) if idle else None,
                 critical=run("sysctl", "-n", "kern.memorystatus_vm_pressure_level").strip() == "4",
                 on_battery="Battery Power" in batt, battery=num(r"(\d+)%", batt))
    else:
        mem = {k: int(v) / 2**20 for k, v in re.findall(r"(\w+):\s+(\d+)", rd("/proc/meminfo"))}
        a = cpu_times()
        time.sleep(0.5)
        d = [y - x for x, y in zip(a, cpu_times())]
        hexa = re.search(r"throttled=0x([0-9a-f]+)", run("vcgencmd", "get_throttled")) if shutil.which("vcgencmd") else None
        thr = bool(int(hexa[1], 16) & 0xF) if hexa else False  # low bits: now; high bits: since boot
        o.update(mem_gb=round(mem.get("MemTotal", 0), 1), mem_avail_gb=round(mem.get("MemAvailable", 0), 1),
                 cpu_busy=round(100 - 100 * (d[3] + d[4]) / max(1, sum(d))), critical=thr, on_battery=False)
    return o


def trusted(path):
    """Claude Code asks its trust question in a folder unless it or a parent was accepted before."""
    try:
        projects = json.loads(rd(os.path.expanduser("~/.claude.json")) or "{}").get("projects", {})
    except ValueError:
        return False
    p = path
    while True:
        if (projects.get(p) or {}).get("hasTrustDialogAccepted") is True:
            return True
        up = os.path.dirname(p)
        if up == p:
            return False
        p = up


def dir_facts(spec):
    path = os.path.realpath(os.path.expanduser(spec))
    o = {"exists": os.path.isdir(path), "trusted": trusted(path) or trusted(os.path.expanduser(spec))}
    if o["exists"]:
        o["head"] = run("git", "-C", path, "rev-parse", "HEAD").strip() or None
        o["branch"] = run("git", "-C", path, "branch", "--show-current").strip() or None
        o["dirty"] = bool(o["head"] and run("git", "-C", path, "status", "--porcelain").strip())
    return o


def main():
    spec = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    o = load_facts()
    o["disk_free_gb"] = shutil.disk_usage(os.path.expanduser("~")).free >> 30
    o["tools"] = [t for t in dict.fromkeys([*TOOLS, *spec.get("tools", [])]) if shutil.which(t)]
    o["hostname"] = socket.gethostname()
    o["python"] = list(sys.version_info[:2])
    if spec.get("config"):
        text = rd(os.path.expanduser(spec["config"]))
        o["config_sha"] = hashlib.sha256(text.encode()).hexdigest() if text else None
    o["dir"] = dir_facts(spec.get("dir") or "~")
    lines = rd(os.path.expanduser(spec["decisions"])).splitlines()[-500:] if spec.get("decisions") else []
    o["decisions"] = lines
    print(json.dumps(o))


main()
