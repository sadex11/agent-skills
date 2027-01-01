"""Unit + shim tests for remote-session. Run: python3 -m unittest discover -s plugins/remote-session/tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "remote-session" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import agent_machines as am  # noqa: E402

MACHINES = TESTS / "machines.toml"


def run(*args, env=None, config=None):
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "m.toml"
        cfg.write_text(MACHINES.read_text() if config is None else config)
        log = Path(d) / "log"
        e = {**os.environ, "REMOTE_SESSION_SHIMS": str(TESTS / "shims"), "AGENT_MACHINES_CONFIG": str(cfg),
             "AGENT_MACHINES_SELF": "mac", "HC_TERMINAL_ID": "t1", "SHIM_LOG": str(log), **(env or {})}
        p = subprocess.run([sys.executable, str(SCRIPTS / "remote_session.py"), *args], capture_output=True,
                           text=True, env=e, timeout=60)
        p.calls = log.read_text() if log.exists() else ""
        return p


class Config(unittest.TestCase):
    def test_aliases_and_self(self):
        cfg = am.load(MACHINES)
        self.assertEqual(am.resolve("Mac", cfg), "mac")
        self.assertEqual(am.resolve("vm", cfg), "devbox")
        self.assertEqual(am.self_key(cfg, "raspi"), "pi")
        with self.assertRaises(am.ConfigError):
            am.resolve("other-box", cfg)

    def test_file_merges_over_defaults(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[machines.pi]\nworkdir = "~/work"\n[machines.box]\naliases = ["b"]\n')
        cfg = am.load(Path(f.name))
        os.unlink(f.name)
        self.assertEqual(cfg["machines"]["pi"]["workdir"], "~/work")
        self.assertEqual(cfg["machines"]["pi"]["hc"], "pi")  # default: the key
        self.assertEqual(cfg["machines"]["pi"]["ssh"], "pi")
        self.assertEqual(cfg["agents"]["claude"]["argv"], ["claude"])  # built in
        self.assertEqual(am.resolve("b", cfg), "box")
        self.assertEqual(cfg["machines"]["box"]["hc"], "box")

    def test_no_machine_is_built_in(self):
        with self.assertRaisesRegex(am.ConfigError, "no machines configured"):
            am.resolve("mac", am.load(Path("/nonexistent")))

    def test_own_name_beats_an_earlier_alias(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "m.toml"
            f.write_text('[machines.pi]\naliases = ["box"]\n[machines.box]\nhc = "big"\n[machines.mac]\naliases = ["big"]\n')
            cfg = am.load(f)
        self.assertEqual((am.resolve("box", cfg), am.resolve("big", cfg)), ("box", "box"))

    def test_hc_target_empty_for_self(self):
        cfg = am.load(MACHINES)
        self.assertEqual(am.hc_target(cfg, "mac", "mac"), "")
        self.assertEqual(am.hc_target(cfg, "pi", "mac"), "pi")


class Start(unittest.TestCase):
    def test_agent_with_footer(self):
        p = run("start", "rpi", "run the tests", "--model", "haiku", "--name", "tests-1", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        cmd = json.loads(p.stdout)["would_run"]
        self.assertEqual(cmd[cmd.index("--on") + 1], "pi")
        self.assertEqual(cmd[cmd.index("--cwd") + 1], "/home/tester/projects")
        i = cmd.index("--")
        self.assertEqual(cmd[i + 1:i + 4], ["claude", "--model", "haiku"])
        self.assertIn("hc send mac/t1", cmd[-1])
        self.assertTrue(cmd[-1].startswith("run the tests"))

    def test_template_no_footer_no_dashdash(self):
        p = run("start", "pi", "look into X", "--template", "researcher", "--dry-run")
        cmd = json.loads(p.stdout)["would_run"]
        self.assertEqual(cmd[-2:], ["researcher", "look into X"])
        self.assertNotIn("--", cmd)

    def test_codex_model_flag(self):
        p = run("start", "devbox", "t", "--agent", "codex", "--model", "o3", "--dry-run")
        cmd = json.loads(p.stdout)["would_run"]
        self.assertIn("-m", cmd)
        self.assertEqual(cmd[cmd.index("-m") - 1], "codex")

    def test_agent_arg_reaches_the_cli_before_the_task(self):
        p = run("start", "pi", "t", "--agent-arg=--chrome", "--agent-arg=--verbose", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        cmd = json.loads(p.stdout)["would_run"]
        i = cmd.index("--")
        self.assertEqual(cmd[i + 1:-1], ["claude", "--chrome", "--verbose"])
        self.assertTrue(cmd[-1].startswith("t\n"))

    def test_local_target_has_no_on(self):
        p = run("start", "mac", "t", "--dry-run")
        cmd = json.loads(p.stdout)["would_run"]
        self.assertNotIn("--on", cmd)
        self.assertIn("hc send t1", cmd[-1])

    def test_unreachable_exits_3_with_wake_hint(self):
        p = run("start", "pi", "t", env={"SHIM_DOWN": "pi"}, config='[machines.pi]\nwake = "pi"\n')
        self.assertEqual(p.returncode, 3)
        self.assertIn("wake-host", p.stderr)
        self.assertNotIn("hc run", p.calls)

    def test_no_wake_hint_when_it_is_not_asleep(self):
        cfg = '[machines.nas]\nwake = "nas"\n[machines.mac]\n'
        p = run("start", "nas", "t", config=cfg)
        self.assertEqual(p.returncode, 3)
        self.assertIn("does not know", p.stderr)
        self.assertNotIn("wake-host", p.stderr)
        p = run("start", "nas", "t", config=cfg, env={"SHIM_HC_DOWN": "1"})
        self.assertIn("does not answer", p.stderr)

    def test_forced_self_may_be_an_alias(self):
        p = run("start", "mac", "t", "--dry-run", env={"AGENT_MACHINES_SELF": "laptop"})
        self.assertNotIn("--on", json.loads(p.stdout)["would_run"])
        self.assertEqual(run("start", "pi", "t", "--dry-run", env={"AGENT_MACHINES_SELF": "nope"}).returncode, 0)

    def test_outlive_parent_only_when_asked(self):
        self.assertNotIn("--outlive-parent", run("start", "pi", "t", "--dry-run").stdout)
        cmd = json.loads(run("start", "pi", "t", "--dry-run", "--outlive-parent").stdout)["would_run"]
        self.assertLess(cmd.index("--outlive-parent"), cmd.index("--"))

    def test_bad_name_and_unknown_machine(self):
        self.assertEqual(run("start", "pi", "t", "--name", "Bad Name!", "--dry-run").returncode, 2)
        self.assertEqual(run("start", "other-box", "t", "--dry-run").returncode, 2)

    def test_start_prints_address(self):
        p = run("start", "pi", "t", "--name", "job")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STARTED pi/t9", p.stdout)
        self.assertIn("--label started-by=remote-session", p.calls)


class Wait(unittest.TestCase):
    def wait(self, waits, *args, **env):
        p = run("wait", "pi/t9", *args, env={"SHIM_WAITS": waits, **env})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout), p.calls.count("hc wait")

    def test_startup_idle_does_not_end_it(self):
        res, calls = self.wait("idle:0 idle:0 idle:1")
        self.assertEqual((res["status"], res["turn"], res["ended"], calls), ("idle", 1, True, 3))

    def test_blocked_before_first_turn_ends_it(self):  # such as the trust question
        res, calls = self.wait("idle:0 blocked:0 idle:1")
        self.assertEqual((res["status"], res["turn"], calls), ("blocked", 0, 2))

    def test_terminal_without_a_task_does_not_hang(self):
        res, calls = self.wait("idle:0", SHIM_LABELS="")
        self.assertEqual((res["status"], res["ended"], calls), ("idle", True, 1))

    def test_never_starting_reports_a_timeout(self):
        res, _ = self.wait("idle:0", "--timeout", "2")
        self.assertEqual((res["ended"], res["reason"], res["turn"]), (False, "timeout", 0))


class Others(unittest.TestCase):
    def test_ls_shows_only_children(self):
        p = run("ls")
        self.assertIn("pi/t9", p.stdout)
        self.assertNotIn("t5", p.stdout)

    def test_close_kills_and_removes(self):
        p = run("close", "pi/t9")
        self.assertEqual(p.returncode, 0)
        self.assertIn("hc kill pi/t9", p.calls)
        self.assertIn("hc rm pi/t9", p.calls)

    def test_send_wait(self):
        p = run("send", "pi/t9", "hello", "--wait")
        self.assertIn("hc send --wait --timeout 600 pi/t9 hello", p.calls)


if __name__ == "__main__":
    unittest.main()
