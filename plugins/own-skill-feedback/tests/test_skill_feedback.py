"""Shim tests for own-skill-feedback (fake gh, no GitHub). Run: python3 -m unittest discover -s plugins/own-skill-feedback/tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent
SCRIPT = PLUGIN / "skills" / "own-skill-feedback" / "scripts" / "feedback.py"
HOOK = PLUGIN / "hooks" / "feedback_nudge.py"
sys.path.insert(0, str(SCRIPT.parent))
import feedback as fb  # noqa: E402


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "db.json"
        self.log = Path(self.tmp.name) / "log"

    def tearDown(self):
        self.tmp.cleanup()

    def fb(self, *args, **extra):
        env = {**extra, **os.environ, "AGENT_SKILLS_FEEDBACK_SHIMS": str(TESTS / "shims"), "SHIM_STATE": str(self.state),
               "SHIM_LOG": str(self.log), "AGENT_SKILLS_FEEDBACK_REPO": "o/r",
               "AGENT_SKILLS_FEEDBACK_STATE": str(Path(self.tmp.name) / "cache"), "GH_TOKEN": "should-not-be-used"}
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def db(self):
        return json.loads(self.state.read_text())["issues"]

    def record(self, sig="plan fails on alias mac", summary="It failed."):
        return self.fb("record", "--skill", "move-session:move-session", "--kind", "script", "--signature", sig,
                       "--summary", summary, "--version", "0.2.1")

    def test_create_then_comment_then_reopen(self):
        r1 = self.record()
        self.assertEqual((r1["action"], r1["issue"]), ("created", 1))
        issue = self.db()[0]
        self.assertEqual(issue["labels"], ["skill-feedback", "skill:move-session", "kind:script"])
        self.assertIn(r1["key"], issue["body"])
        self.assertTrue(issue["title"].startswith("[move-session] script:"))
        r2 = self.record(sig="  Plan FAILS on alias   mac ")  # same signature, normalised
        self.assertEqual((r2["action"], r2["issue"]), ("commented", 1))
        db = json.loads(self.state.read_text())
        db["issues"][0]["state"] = "CLOSED"
        self.state.write_text(json.dumps(db))
        r3 = self.record()
        self.assertEqual(r3["action"], "reopened")
        self.assertEqual(self.db()[0]["state"], "OPEN")
        self.assertIn("Recurred", self.db()[0]["comments"][-1])
        self.assertEqual(self.record(sig="another defect")["issue"], 2)

    def test_decision_keeps_situation_and_answer(self):
        args = ("record", "--skill", "device-chooser", "--signature", "evals|heavy|-|all-busy", "--summary", "All were busy.",
                "--version", "1", "--kind", "decision")
        self.fb(*args, "--resolution", "wait for the VM")
        issue = self.db()[0]
        self.assertIn("kind:decision", issue["labels"])
        self.assertIn("## Situation\nAll were busy.", issue["body"])
        self.assertIn("## How the user decided\nwait for the VM", issue["body"])
        self.fb(*args, "--resolution", "use the pi")
        self.assertIn("use the pi", self.db()[0]["comments"][-1])
        with self.assertRaises(AssertionError):
            self.fb(*args)

    def test_more_secret_shapes(self):
        for text, secret in (("Authorization: Bearer abcdef123456", "abcdef123456"), ('{"token": "xyz987"}', "xyz987"),
                             ("postgres://app:hunter2@db/x", "hunter2"), ("token: Bearer abcdef123456", "abcdef123456"),
                             ("password=hunter2", "hunter2")):
            self.assertNotIn(secret, fb.redact(text), text)
        self.record(sig="fails with token=abc123xyz")
        self.assertNotIn("abc123xyz", self.db()[0]["title"])

    def test_dedup_without_cache_uses_rest_list(self):
        self.record()
        (Path(self.tmp.name) / "cache" / "keys.json").unlink()
        self.assertEqual(self.record()["action"], "commented")
        self.assertIn("gh api -X GET repos/o/r/issues", self.log.read_text())

    def test_dedup_when_list_lags(self):
        self.record(sig="older one")
        self.record()
        (Path(self.tmp.name) / "cache" / "keys.json").unlink()
        r = self.fb("record", "--skill", "move-session", "--kind", "script", "--signature", "plan fails on alias mac",
                    "--summary", "again", SHIM_LIST_LAG="1")
        self.assertEqual((r["action"], r["issue"]), ("commented", 2))
        self.assertIn("gh api repos/o/r/issues/2", self.log.read_text())

    def test_gh_token_is_not_passed_to_gh(self):
        self.record()
        self.assertNotIn("[GH_TOKEN set]", self.log.read_text())

    def test_later_and_now(self):
        self.record()
        self.fb("later", "1", "--note", "after the release")
        self.assertIn("fix-later", self.db()[0]["labels"])
        self.assertIn("later", self.db()[0]["comments"][-1])
        self.fb("now", "1")
        self.assertNotIn("fix-later", self.db()[0]["labels"])

    def test_brief(self):
        self.record()
        b = self.fb("brief", "1")
        self.assertEqual(b["skill"], "move-session")
        self.assertIn("Fixes o/r#1", b["brief"])
        self.assertIn("fix/move-session-1", b["brief"])

    def test_no_repo_configured(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_SKILLS_FEEDBACK")}
        env.update(AGENT_SKILLS_FEEDBACK_CONFIG=str(Path(self.tmp.name) / "none.toml"))
        p = subprocess.run([sys.executable, str(SCRIPT), "where"], capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no skills repo configured", p.stdout + p.stderr)

    def test_redact(self):
        t = fb.redact("token=abc123 ghp_" + "a" * 30 + " mac 02:00:00:00:00:01")
        self.assertNotIn("abc123", t)
        self.assertNotIn("ghp_", t)
        self.assertIn("<mac-address>", t)


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def transcript(self, *entries):
        p = self.dir / "t.jsonl"
        p.write_text("".join(json.dumps(e) + "\n" for e in entries))
        return p

    @staticmethod
    def skill(name):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Skill",
                                                               "input": {"skill": name}}]}}

    @staticmethod
    def bash(cmd):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                               "input": {"command": cmd}}]}}

    def hook(self, transcript, active=False, sid="s1", **env):
        e = {**os.environ, "AGENT_SKILLS_FEEDBACK_SKILLS": "move-session,wake-host,own-skill-feedback",
             "AGENT_SKILLS_FEEDBACK_CONFIG": str(self.dir / "config.toml"), "AGENT_SKILLS_FEEDBACK_REPO": "o/r",
             "AGENT_SKILLS_FEEDBACK_STATE": str(self.dir / "state"), **env}
        inp = json.dumps({"session_id": sid, "transcript_path": str(transcript), "stop_hook_active": active})
        p = subprocess.run([sys.executable, str(HOOK)], input=inp, capture_output=True, text=True, env=e, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def test_blocks_once_per_skill_and_session(self):
        t = self.transcript(self.skill("move-session:move-session"), self.skill("arb-db"))
        out = self.hook(t)
        self.assertEqual(out["decision"], "block")
        self.assertIn("move-session", out["reason"])
        self.assertNotIn("arb-db", out["reason"])
        self.assertIsNone(self.hook(t))
        self.assertIsNotNone(self.hook(t, sid="s2"))

    def test_repo_from_the_config_file(self):
        (self.dir / "config.toml").write_text('repo = "o/r"\n')
        self.assertIsNotNone(self.hook(self.transcript(self.skill("move-session")), AGENT_SKILLS_FEEDBACK_REPO=""))

    def test_second_skill_later_in_session(self):
        t = self.transcript(self.skill("move-session"))
        self.hook(t)
        t = self.transcript(self.skill("move-session"), self.skill("wake-host:wake-host"))
        out = self.hook(t)
        self.assertIn("wake-host", out["reason"])
        self.assertNotIn("move-session,", out["reason"])

    def test_slash_command_counts(self):
        t = self.transcript({"type": "user", "message": {"content": "<command-name>/wake-host</command-name>"}})
        self.assertIsNotNone(self.hook(t))

    def test_quiet_cases(self):
        t = self.transcript(self.skill("move-session"))
        self.assertIsNone(self.hook(t, active=True))
        self.assertIsNone(self.hook(t, AGENT_SKILLS_FEEDBACK="off"))
        self.assertIsNone(self.hook(t, AGENT_SKILLS_FEEDBACK_REPO=""))  # no skills repo configured
        self.assertIsNone(self.hook(self.transcript(self.skill("own-skill-feedback"))))
        done = self.transcript(self.skill("move-session"),
                               self.bash("~/x/scripts/own-skill-feedback record --skill move-session --kind gap ..."))
        self.assertIsNone(self.hook(done, sid="s9"))

    def test_own_skills_from_repo_marketplace(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("nudge", HOOK)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        os.environ.pop("AGENT_SKILLS_FEEDBACK_SKILLS", None)
        os.environ["CLAUDE_PLUGIN_ROOT"] = str(PLUGIN)
        try:
            names = mod.own_skills()
        finally:
            os.environ.pop("CLAUDE_PLUGIN_ROOT")
        self.assertIn("move-session", names)
        self.assertIn("own-skill-feedback", names)


if __name__ == "__main__":
    unittest.main()
