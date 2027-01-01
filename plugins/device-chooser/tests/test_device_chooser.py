"""Unit + shim tests for device-chooser. Run: python3 -m unittest discover -s plugins/device-chooser/tests"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "device-chooser" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import device_chooser as dc  # noqa: E402

ALL = ["claude", "codex", "hc", "git"]
TERM = '{"address":"%s","status":"working"}'


def facts(cores=4, load=0.0, mem=6.0, **over):
    return {"os": "linux", "arch": "x86_64", "cores": cores, "load1": load, "cpu_busy": round(100 * min(load, cores) / cores),
            "mem_avail_gb": mem, "mem_gb": 8.0, "disk_free_gb": 50, "tools": ALL + ["docker"], "critical": False,
            "on_battery": False, "dir": {"exists": True, "trusted": True}, **over}


DEVBOX = facts()
PI = facts(mem=3.0, arch="arm64", tools=ALL)
MAC = facts(cores=12, mem=12.0, os="darwin", arch="arm64")
BUSY = {"load": 9.0}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "log"

    def tearDown(self):
        self.tmp.cleanup()

    def run_dc(self, *args, probes=None, config=None, me="devbox", rc=0, **env):
        (self.dir / "m.toml").write_text(config or (TESTS / "machines.toml").read_text())
        e = {**os.environ, "DEVICE_CHOOSER_SHIMS": str(TESTS / "shims"), "DEVICE_CHOOSER_STATE": str(self.dir / "state"),
             "AGENT_MACHINES_CONFIG": str(self.dir / "m.toml"), "AGENT_MACHINES_SELF": me, "SHIM_LOG": str(self.log), **env}
        if probes is not None:
            (self.dir / "p.json").write_text(json.dumps(probes))
            e["DEVICE_CHOOSER_PROBES"] = str(self.dir / "p.json")
        p = subprocess.run([sys.executable, str(SCRIPTS / "device_chooser.py"), *args], capture_output=True, text=True,
                           env=e, timeout=60)
        self.assertEqual(p.returncode, rc, p.stderr)
        return p

    def choose(self, *args, devbox=DEVBOX, pi=PI, mac=MAC, **kw):
        p = self.run_dc("choose", *args, probes={"devbox": devbox, "pi": pi, "mac": mac}, **kw)
        return json.loads(p.stdout)

    def where(self, r):
        return {a["machine"]: a["jobs"] for a in r["assignments"]}

    def why(self, r, machine):
        return " ".join(next(m for m in r["machines"] if m["machine"] == machine)["why"])


class Placement(Case):
    def test_stays_here_while_there_is_room(self):
        r = self.choose("--weight", "normal", "--jobs", "2")
        self.assertEqual((r["verdict"], self.where(r)), ("go", {"devbox": 2}))
        self.assertTrue(r["assignments"][0]["here"])

    def test_busy_here_goes_to_the_free_machine_with_most_room(self):
        r = self.choose("--weight", "normal", devbox=facts(**BUSY))
        self.assertEqual(self.where(r), {"mac": 1})

    def test_batch_uses_all_three_machines(self):
        r = self.choose("--weight", "normal", "--jobs", "14")
        self.assertEqual((r["verdict"], self.where(r), r["waiting"]), ("go", {"devbox": 4, "mac": 10}, 0))
        r = self.choose("--weight", "normal", "--jobs", "30")
        self.assertEqual((self.where(r), r["waiting"]), ({"devbox": 4, "mac": 11, "pi": 2}, 13))

    def test_little_memory_limits_the_room(self):
        r = self.choose("--weight", "normal", "--jobs", "4", devbox=facts(mem=1.6))
        self.assertEqual(self.where(r), {"devbox": 1, "mac": 3})

    def test_heavy_batch_asks_only_for_the_laptop(self):
        r = self.choose("--weight", "heavy", "--kind", "evals", "--jobs", "4")
        self.assertEqual((r["verdict"], self.where(r)), ("ask", {"devbox": 1, "pi": 1}))
        self.assertEqual((r["key"], r["options"], r["waiting"]), ("evals|heavy|-|heavy-needs-yes:mac", ["mac", "wait"], 2))
        r = self.choose("--weight", "heavy", "--jobs", "4", "--allow", "laptop")
        self.assertEqual((r["verdict"], self.where(r)), ("go", {"devbox": 1, "pi": 1, "mac": 2}))

    def test_running_heavy_jobs_count(self):
        r = self.choose("--weight", "heavy", "--allow", "mac", "--jobs", "3",
                        SHIM_HEAVY=",".join(TERM % a for a in ("t1", "pi/t2", "mac/t3")))
        self.assertEqual((self.where(r), r["waiting"]), ({"mac": 1}, 2))
        self.assertIn("max_heavy 1 reached", self.why(r, "devbox"))

    def test_max_agents(self):
        cfg = (TESTS / "machines.toml").read_text() + "\n[machines.devbox.choose]\nmax_agents = 2\n"
        r = self.choose("--weight", "light", config=cfg, SHIM_TERMINALS=",".join([TERM % "t1", TERM % "t2"]))
        self.assertEqual(self.where(r), {"mac": 1})

    def test_light_job_runs_even_when_all_are_busy(self):
        r = self.choose("--weight", "light", devbox=facts(**BUSY), pi=facts(**BUSY), mac=facts(cores=8, load=20.0))
        self.assertEqual(self.where(r), {"devbox": 1})
        self.assertIn("busy", r["assignments"][0]["notes"][0])

    def test_start_command_keeps_the_labels(self):
        r = self.choose("--weight", "heavy", "--agent", "codex", "--exclude", "devbox")
        cmd = r["assignments"][0]["start"]
        self.assertIn("remote-session/scripts/remote-session start pi", cmd)
        self.assertIn("--label weight=heavy", cmd)
        self.assertIn("--agent codex", cmd)

    def test_nothing_is_started(self):
        self.choose("--weight", "heavy", "--jobs", "9")
        self.assertNotIn("hc run", self.log.read_text())


class Limits(Case):
    def test_browser_only_on_its_machine(self):
        r = self.choose("--weight", "light", "--need", "browser", "--kind", "browser", me="pi")
        self.assertEqual(self.where(r), {"mac": 1})
        self.assertIn("--agent-arg=--chrome", r["assignments"][0]["start"])

    def test_sleeping_browser_machine_is_woken(self):
        r = self.choose("--weight", "light", "--need", "browser", mac=None, me="pi")
        self.assertEqual((r["verdict"], r["machine"], r["needs_yes"]), ("wake", "mac", False))

    def test_a_free_machine_beats_waking(self):
        r = self.choose("--weight", "normal", mac=None, devbox=facts(**BUSY))
        self.assertEqual(self.where(r), {"pi": 1})

    def test_waking_for_heavy_needs_a_yes(self):
        r = self.choose("--weight", "heavy", mac=None, devbox=facts(**BUSY), pi=facts(**BUSY))
        self.assertEqual((r["verdict"], r["needs_yes"]), ("wake", True))
        r = self.choose("--weight", "heavy", "--exclude", "mac", mac=None, devbox=facts(**BUSY), pi=facts(**BUSY))
        self.assertEqual(r["verdict"], "ask")

    def test_architecture_and_tools(self):
        r = self.choose("--weight", "normal", "--need", "arm64", "--need", "docker")
        self.assertEqual(self.where(r), {"mac": 1})
        self.assertIn("docker not found there", self.why(r, "pi"))
        self.assertIn("x86_64, not arm64", self.why(r, "devbox"))

    def test_untrusted_or_missing_folder(self):
        r = self.choose("--weight", "normal", "--exclude", "devbox", mac=facts(dir={"exists": False}),
                        pi=facts(dir={"exists": True, "trusted": False}))
        self.assertEqual((r["verdict"], r["options"], r["key"]), ("ask", [], None))
        self.assertIn("trust question", r["question"])
        r = self.choose("--weight", "normal", "--agent", "codex", "--exclude", "devbox", "--exclude", "mac",
                        pi=facts(dir={"exists": True, "trusted": False}))
        self.assertEqual(self.where(r), {"pi": 1})

    def test_battery_needs_a_yes_for_heavy_only(self):
        mac = facts(cores=12, mem=12.0, on_battery=True)
        self.assertEqual(self.where(self.choose("--weight", "normal", mac=mac, me="mac")), {"mac": 1})
        r = self.choose("--weight", "heavy", "--exclude", "pi", "--exclude", "devbox", mac=mac, me="mac")
        self.assertEqual(r["key"], "work|heavy|-|heavy-needs-yes+on-battery:mac")

    def test_critical_machine_gets_not_even_light_jobs(self):
        r = self.choose("--weight", "light", "--exclude", "mac", "--exclude", "pi", devbox=facts(critical=True))
        self.assertEqual((r["verdict"], r["options"]), ("ask", ["wait"]))

    def test_config_no_heavy(self):
        cfg = (TESTS / "machines.toml").read_text().replace('"ask"', '"no"')
        r = self.choose("--weight", "heavy", "--allow", "mac", "--jobs", "5", config=cfg)
        self.assertNotIn("mac", self.where(r))

    def test_a_machine_that_sleeps_asks_by_default(self):
        cfg = (TESTS / "machines.toml").read_text().replace('heavy = "ask"\n', "")
        r = self.choose("--weight", "heavy", "--exclude", "pi", "--exclude", "devbox", config=cfg)
        self.assertEqual(r["verdict"], "ask")

    def test_hc_down_leaves_this_machine(self):
        r = self.choose("--weight", "normal", SHIM_HC_DOWN="1")
        self.assertEqual(self.where(r), {"devbox": 1})
        r = self.choose("--weight", "normal", devbox=facts(**BUSY), SHIM_HC_DOWN="1")
        self.assertEqual(r["verdict"], "ask")  # not `wake`: nobody knows whether the mac sleeps

    def test_usage_errors(self):
        for args in (["--weight", "normal", "--jobs", "0"], ["--weight", "normal", "--exclude", "nas"],
                     ["--weight", "normal", "--kind", "a|b"], ["--weight", "huge"]):
            self.run_dc("choose", *args, probes={}, rc=2)
        self.run_dc("choose", "--weight", "light", config="# empty\n", probes={}, rc=2)
        self.run_dc("choose", "--weight", "heavy", probes={"devbox": DEVBOX}, rc=2,
                    config='[machines.devbox.choose]\nheavy = "maybe"\n')


class Prefer(Case):
    PREFER = (TESTS / "machines.toml").read_text().replace('heavy = "ask"', 'heavy = "yes"\nprefer = 1')

    def test_preferred_machine_goes_first_even_before_here(self):
        r = self.choose("--weight", "heavy", "--jobs", "3", config=self.PREFER)
        self.assertEqual([(a["machine"], a["jobs"]) for a in r["assignments"]], [("mac", 2), ("devbox", 1)])

    def test_preferred_but_busy_or_asleep_is_passed_over(self):
        self.assertEqual(self.where(self.choose("--weight", "heavy", config=self.PREFER, mac=facts(load=9.0))), {"devbox": 1})
        self.assertEqual(self.where(self.choose("--weight", "heavy", config=self.PREFER, mac=None)), {"devbox": 1})

    def test_has_names_what_the_probe_cannot_see(self):
        cfg = (TESTS / "machines.toml").read_text() + '\n[machines.pi.choose]\nhas = ["GPU", "browser"]\n'
        self.assertEqual(self.where(self.choose("--weight", "light", "--need", "gpu", config=cfg)), {"pi": 1})
        r = self.choose("--weight", "light", "--need", "browser", "--exclude", "mac", config=cfg)
        self.assertEqual(self.where(r), {"pi": 1})
        self.assertEqual(self.choose("--weight", "light", "--need", "gpu")["options"], [])

    def test_bad_values(self):
        for line in ('prefer = "yes"', "prefer = true", 'has = "gpu"'):
            self.run_dc("choose", "--weight", "light", probes={"devbox": DEVBOX}, rc=2,
                        config=f"[machines.devbox.choose]\n{line}\n")


class Setup(Case):
    NAS = (TESTS / "machines.toml").read_text() + '''
[machines.nas]
address = "192.0.2.50"
user = "me"
hostnames = ["nas-host"]
workdir = "~/projects"
'''

    def there(self, host, **over):
        import hashlib
        return facts(hostname=host, python=[3, 12], config_sha=hashlib.sha256(self.NAS.encode()).hexdigest(), **over)

    def setup_nas(self, *args, rc, nas=None, **kw):
        probes = {"devbox": facts(hostname="devbox-host", python=[3, 12]), "pi": self.there("raspi"),
                  "mac": self.there("macbook.local"), "nas": nas or self.there("nas-host")}
        return self.run_dc("setup", *args, probes=probes, config=self.NAS, rc=rc, **kw).stdout

    def test_new_machine_by_ip(self):
        self.assertIn("hc machine add me@192.0.2.50 --name nas", self.setup_nas(rc=1))
        self.assertNotIn("hc machine add", self.log.read_text())  # a check changes nothing
        self.assertIn("ready", self.setup_nas("nas", "--link", rc=0))
        self.assertIn("hc machine add me@192.0.2.50 --name nas --install", self.log.read_text())
        self.assertNotIn("not ", self.setup_nas(rc=0))
        r = self.run_dc("choose", "--weight", "normal", "--exclude", "devbox", "--exclude", "mac", "--exclude", "pi",
                        probes={"nas": self.there("nas-host")}, config=self.NAS)
        self.assertEqual(self.where(json.loads(r.stdout)), {"nas": 1})

    def test_failed_link_is_explained(self):
        out = self.setup_nas("nas", "--link", rc=1, SHIM_ADD_FAILS="1")
        self.assertIn("Permission denied", out)
        self.assertIn("ssh me@192.0.2.50 true", out)

    def test_every_gap_is_named(self):
        bad = facts(hostname="raspi", python=[3, 9], tools=["hc"], config_sha=None, dir={"exists": False})
        out = self.setup_nas("nas", "--link", rc=1, nas=bad)
        for text in ('hostnames = ["raspi"]', "counts as pi", "need 3.11", "claude not installed", "no folder ~/projects",
                     "no config file"):
            self.assertIn(text, out)
        self.assertIn("trust question", self.setup_nas("nas", rc=1, nas=self.there("nas-host", dir={"exists": True, "trusted": False})))

    def test_this_machine_unknown(self):
        self.assertIn("is not in", self.setup_nas("pi", rc=1, me="nobody"))

    def test_copy_config_keeps_the_old_file(self):
        home = self.dir / "h"
        d = home / ".config/agent-machines"
        d.mkdir(parents=True)
        (d / "machines.toml").write_text("# old\n")
        env = dict(SHIM_HOME=str(home), config=self.NAS)
        out = self.run_dc("setup", "pi", rc=1, **env).stdout
        self.assertIn("differs from the one here", out)
        self.assertEqual((d / "machines.toml").read_text(), "# old\n")
        self.assertIn("config file copied", self.run_dc("setup", "pi", "--copy-config", rc=1, **env).stdout)
        self.assertEqual((d / "machines.toml").read_text(), self.NAS)
        self.assertEqual((d / "machines.toml").stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.read_text() for p in d.glob("*.bak-*")], ["# old\n"])
        self.assertNotIn("config file", self.run_dc("setup", "pi", rc=1, **env).stdout)  # now the same


class Remember(Case):
    def ask(self, **kw):
        return self.choose("--weight", "heavy", "--kind", "evals", "--exclude", "pi", "--exclude", "devbox", **kw)

    def remember(self, key, choice, rc=0):
        return self.run_dc("remember", "--key", key, "--choice", choice, "--situation", "evals while devbox was full", rc=rc)

    def test_yes_is_reused_for_the_same_kind_only(self):
        self.remember(self.ask()["key"], "mac")
        r = self.ask()
        self.assertEqual((r["verdict"], self.where(r)), ("go", {"mac": 1}))
        self.assertIn(r["remembered"], r["assignments"][0]["notes"][0])
        other = self.choose("--weight", "heavy", "--kind", "build", "--exclude", "pi", "--exclude", "devbox")
        self.assertEqual(other["verdict"], "ask")

    def test_yes_does_not_lift_the_limits(self):
        self.remember(self.ask()["key"], "mac")
        r = self.ask(SHIM_HEAVY=",".join([TERM % "mac/t1", TERM % "mac/t2"]))
        self.assertEqual(self.where(r), {})

    def test_wait_forget_and_latest_wins(self):
        key = self.ask()["key"]
        self.remember(key, "mac")
        d = json.loads(self.remember(key, "wait").stdout)
        self.assertEqual(self.ask()["verdict"], "wait")
        self.run_dc("forget", d["id"])
        self.assertEqual(self.ask()["verdict"], "ask")
        self.run_dc("forget", d["id"], rc=1)

    def test_all_busy(self):
        full = dict(devbox=facts(**BUSY), pi=facts(**BUSY), mac=facts(cores=8, load=20.0))
        r = self.choose("--weight", "normal", "--kind", "tests", **full)
        self.assertEqual((r["verdict"], r["key"], r["options"]),
                         ("ask", "tests|normal|-|all-busy", ["devbox", "pi", "mac", "wait"]))
        self.remember(r["key"], "pi")
        r = self.choose("--weight", "normal", "--kind", "tests", "--jobs", "3", **full)
        self.assertEqual((self.where(r), r["waiting"]), ({"pi": 1}, 2))

    def test_bad_key_or_choice(self):
        self.remember("nonsense", "mac", rc=2)
        self.remember("evals|heavy|-|heavy-needs-yes:mac", "pi", rc=2)

    def test_answers_travel_between_machines(self):
        entry = {"id": dc.decision_id("evals|heavy|-|heavy-needs-yes:mac"), "at": 5.0, "choice": "mac",
                 "key": "evals|heavy|-|heavy-needs-yes:mac", "situation": "asked on the pi"}
        r = self.ask(pi={**PI, "decisions": ["not json", json.dumps(entry)]})
        self.assertEqual(r["remembered"], entry["id"])
        self.assertIn("asked on the pi", self.run_dc("decisions").stdout)  # kept here now
        self.run_dc("forget", entry["id"])  # newer than the pi's entry, so it stays forgotten
        self.assertEqual(self.ask(pi={**PI, "decisions": [json.dumps(entry)]})["verdict"], "ask")


class Repo(Case):
    def git(self, d, *a):
        return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True,
                              capture_output=True, text=True).stdout.strip()

    def setUp(self):
        super().setUp()
        self.home = (self.dir / "home").resolve()
        self.app = self.home / "projects" / "app"
        self.app.mkdir(parents=True)
        self.git(self.app, "init", "-q")
        self.git(self.app, "commit", "-q", "--allow-empty", "-m", "a")
        self.head = self.git(self.app, "rev-parse", "HEAD")

    def pick(self, repo=None, **there):
        d = {"exists": True, "trusted": True, "head": self.head, "dirty": False, **there}
        return self.choose("--weight", "normal", "--exclude", "devbox", "--exclude", "mac", "--repo", str(repo or self.app),
                           pi=facts(dir=d), HOME=str(self.home))["assignments"][0]

    def test_same_commit_has_no_note(self):
        a = self.pick()
        self.assertEqual((a["cwd"], a["notes"]), ("~/projects/app", []))

    def test_other_commit_and_changes_are_noted(self):
        self.assertIn("push", self.pick(head="f" * 40)["notes"][0])
        self.assertIn("worktree", self.pick(dirty=True)["notes"][0])
        (self.app / "new").write_text("x")
        self.assertIn("uncommitted changes here", self.pick()["notes"][0])

    def test_broken_git_is_noted_not_taken_as_equal(self):
        bad = self.dir / "bin"
        bad.mkdir()
        (bad / "git").write_text("#!/bin/sh\nexit 1\n")
        (bad / "git").chmod(0o755)
        old, os.environ["PATH"] = os.environ["PATH"], f"{bad}{os.pathsep}{os.environ['PATH']}"
        try:
            self.assertIn("nobody knows", self.pick()["notes"][0])
        finally:
            os.environ["PATH"] = old

    def test_folder_that_only_exists_elsewhere(self):
        r = self.choose("--weight", "light", "--repo", str(self.home / "projects/other"), "--exclude", "mac", HOME=str(self.home))
        self.assertEqual((self.where(r), r["assignments"][0]["cwd"]), ({"pi": 1}, "~/projects/other"))
        self.assertIn("no folder", self.why(r, "devbox"))

    def test_worktree_maps_to_the_main_checkout(self):
        self.git(self.app, "worktree", "add", "-q", str(self.app / "wt"), "-b", "b")
        (self.app / ".git" / "info" / "exclude").write_text("wt\n")
        self.assertEqual(self.pick(self.app / "wt")["cwd"], "~/projects/app")

    def test_same_checkout_beats_more_room(self):
        old = {"exists": True, "trusted": True, "head": "f" * 40}
        r = self.choose("--weight", "normal", "--repo", str(self.app), "--exclude", "devbox", HOME=str(self.home),
                        mac=facts(cores=12, dir=old), pi=facts(dir={**old, "head": self.head}))
        self.assertEqual(self.where(r), {"pi": 1})


class Transport(Case):
    """The real probe, run through a fake hc that executes it on this computer."""

    def test_probe_reports_every_machine(self):
        home = self.dir / "h"
        (home / "projects").mkdir(parents=True)
        (home / ".claude.json").write_text(json.dumps({"projects": {str(home.resolve()): {"hasTrustDialogAccepted": True}}}))
        p = self.run_dc("probe", "--json", SHIM_DOWN="pi", SHIM_HOME=str(home), HOME=str(home))
        got = json.loads(p.stdout)
        self.assertEqual(got["pi"]["down"], "no-answer")
        for k in ("devbox", "mac"):
            self.assertGreater(got[k]["cores"], 0)
            self.assertGreater(got[k]["mem_avail_gb"], 0)
            self.assertIn("git", got[k]["tools"])
            self.assertEqual((got[k]["dir"]["exists"], got[k]["dir"]["trusted"]), (True, True))
        self.assertIn("connection lost", self.run_dc("probe", SHIM_DOWN="pi").stdout)

    def test_any_tool_can_be_asked_for(self):
        (self.dir / "h" / "projects").mkdir(parents=True)
        home = str(self.dir / "h")
        for tool, verdict in (("sh", "go"), ("no-such-tool", "ask")):
            r = json.loads(self.run_dc("choose", "--weight", "light", "--agent", "sh", "--need", tool, SHIM_DOWN="pi",
                                       SHIM_HOME=home, HOME=home).stdout)
            self.assertEqual(r["verdict"], verdict, r)

    def test_side_by_side_install_finds_remote_session(self):
        for n in ("device-chooser", "remote-session"):
            src = TESTS.parents[1] / n / "skills" / n
            shutil.copytree(src, self.dir / "skills" / n)
        code = "import device_chooser as d; print(d.remote_session_script())"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                             cwd=self.dir / "skills/device-chooser/scripts", env={**os.environ, "HOME": str(self.dir)}).stdout
        self.assertEqual(Path(out.strip()), (self.dir / "skills/remote-session/scripts/remote-session").resolve())


if __name__ == "__main__":
    unittest.main()
