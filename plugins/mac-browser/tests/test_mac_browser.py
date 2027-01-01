"""Shim tests for mac-browser: no browser, no agent, no network.
Run: python3 -m unittest discover -s plugins/mac-browser/tests"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "mac-browser" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import mac_browser as mb  # noqa: E402


def run(*args, mode="ready", me="pi", config='[browser]\nmachine = "mac"\napp = "Brave Browser"\n', **extra):
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "m.toml"
        cfg.write_text((TESTS / "machines.toml").read_text() + config)
        log = Path(d) / "log"
        env = {**os.environ, "MAC_BROWSER_SHIMS": str(TESTS / "shims"), "AGENT_MACHINES_CONFIG": str(cfg),
               "AGENT_MACHINES_SELF": me, "SHIM_MODE": mode, "SHIM_LOG": str(log), **extra}
        p = subprocess.run([sys.executable, str(SCRIPTS / "mac_browser.py"), *args], capture_output=True, text=True,
                           env=env, timeout=120)
        p.calls = log.read_text() if log.exists() else ""
        return p


class Prompt(unittest.TestCase):
    def test_rules_and_sites(self):
        p = mb.job_prompt("get X", ["example.com"])
        self.assertIn("Read only", p)
        self.assertIn("Visit only these sites: example.com", p)
        self.assertIn("result.json", p)
        self.assertTrue(p.rstrip().endswith("get X"))
        self.assertNotIn("Visit only", mb.job_prompt("t", []))

    def test_act_rules(self):
        p = mb.job_prompt("send X", ["example.com"], act=True)
        self.assertNotIn("Read only", p)
        self.assertIn("never buy", p)
        self.assertIn("Never type passwords", p)
        self.assertIn("Visit only these sites: example.com", p)


class Check(unittest.TestCase):
    def test_ready(self):
        p = run("check")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("READY", p.stdout)
        self.assertIn("--on mac", p.calls)

    def test_down_is_3(self):
        p = run("check", mode="down")
        self.assertEqual(p.returncode, 3)
        self.assertIn("wake-host", p.stderr)

    def test_no_browser_is_5(self):
        self.assertEqual(run("check", mode="nobrowser").returncode, 5)

    def test_on_the_mac_itself_no_on(self):
        p = run("check", me="mac")
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("--on", p.calls)


class Fetch(unittest.TestCase):
    def test_ok_returns_result_and_cleans_up(self):
        p = run("fetch", "heading of example.com", "--site", "example.com", "--timeout", "30")
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["data"]["heading"], "Example Domain")
        self.assertIn("claude -p --chrome", p.calls)
        self.assertIn("--no-notify", p.calls)
        self.assertIn("hc rm mac/t7", p.calls)
        self.assertIn("rm -rf /Users/tester/.cache/mac-browser/mb-", p.calls)

    def test_keep_keeps_folder(self):
        p = run("fetch", "t", "--keep", "--timeout", "30")
        self.assertNotIn("rm -rf", p.calls)
        self.assertTrue(json.loads(p.stdout)["job"]["folder"].startswith("/Users/tester/.cache/mac-browser/"))

    def test_no_result_file_is_error(self):
        p = run("fetch", "t", "--timeout", "30", mode="noresult")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["status"], "error")

    def test_browser_not_ready_without_start(self):
        p = run("fetch", "t", mode="nobrowser")
        self.assertEqual(p.returncode, 5)
        self.assertNotIn("hc run", p.calls)

    def test_down(self):
        self.assertEqual(run("fetch", "t", mode="down").returncode, 3)


class Act(unittest.TestCase):
    def act(self, *args, **kw):
        with tempfile.TemporaryDirectory() as d:
            p = run("fetch", "t", "--act", "--site", "example.com", "--timeout", "30", "--out", d, *args, **kw)
            return p, {f.name: f.read_bytes() for f in Path(d).iterdir()}

    def test_copies_only_new_downloads(self):
        p, files = self.act(SHIM_DOWNLOAD="my design (1).zip")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(files, {"my design (1).zip": b"hello"})
        got = json.loads(p.stdout)["downloads"]
        self.assertEqual([d["file"] for d in got], ["/Users/tester/Downloads/my design (1).zip"])
        self.assertTrue(got[0]["path"].endswith("/my design (1).zip"))
        self.assertIn("never buy", p.calls)

    def test_no_download(self):
        p, files = self.act()
        self.assertEqual((json.loads(p.stdout)["downloads"], files), ([], {}))

    def test_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.zip").write_text("mine")
            p = run("fetch", "t", "--act", "--site", "example.com", "--timeout", "30", "--out", d,
                    SHIM_DOWNLOAD="a.zip")
            self.assertIn("already exists", json.loads(p.stdout)["downloads"][0]["error"])
            self.assertEqual((Path(d) / "a.zip").read_text(), "mine")

    def test_unreadable_downloads_folder_starts_nothing(self):
        p, _ = self.act(mode="nodownloads")
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("hc run", p.calls)

    def test_usage(self):
        self.assertEqual(run("fetch", "t", "--act").returncode, 2)
        self.assertEqual(run("fetch", "t", "--out", "x").returncode, 2)

    def test_read_only_job_ignores_downloads(self):
        p = run("fetch", "t", "--timeout", "30", SHIM_DOWNLOAD="a.zip")
        self.assertNotIn("downloads", json.loads(p.stdout))
        self.assertNotIn("ls -1Ap", p.calls)
        self.assertIn("Read only", p.calls)


class LinkLoss(unittest.TestCase):
    """A lost look at a running job must not end it."""

    def finish(self, replies):
        sys.path.insert(0, str(SCRIPTS))
        import mac_browser as mb
        gets = iter(replies)
        fake = lambda cmd, timeout=60: next(gets) if cmd[1] == "get" else (0, "", "")  # noqa: E731
        with mock.patch.object(mb, "run", fake), mock.patch.object(mb, "LOOK_PAUSE", 0):
            return mb.wait_finished("mac/t1", time.time() + 30)

    def test_short_loss_is_survived(self):
        got = self.finish([(1, "", "lost")] * 3 + [(0, '{"state": "live"}', ""), (0, '{"state": "finished"}', "")])
        self.assertEqual(got["state"], "finished")

    def test_gone_for_good_ends(self):
        self.assertEqual(self.finish([(1, "", "gone")] * 15), {})


if __name__ == "__main__":
    unittest.main()
