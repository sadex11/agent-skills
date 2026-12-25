"""Unit + shim tests for move-session. Run: python3 -m unittest discover -s plugins/move-session/tests"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent / "skills" / "move-session"
SCRIPT = SKILL / "scripts" / "move_session.py"
sys.path.insert(0, str(SCRIPT.parent))
import move_session as ms  # noqa: E402

# Not under /tmp: move-session treats /tmp sessions as "transcript only" on purpose.
TMP_BASE = Path.home() / ".cache" / "move-session-tests"
TMP_BASE.mkdir(parents=True, exist_ok=True)


MACHINES = TESTS / "machines.toml"
HOSTS = ms.am.load(MACHINES)["machines"]


def install_machines(home):
    cfg = home / ".config" / "agent-machines"
    cfg.mkdir(parents=True)
    shutil.copy(MACHINES, cfg / "machines.toml")


class PureFunctions(unittest.TestCase):
    def test_resolve_target_aliases(self):
        h = HOSTS
        self.assertEqual(ms.resolve_target("Mac", h), "mac")
        self.assertEqual(ms.resolve_target("vm", h), "devbox")
        self.assertEqual(ms.resolve_target("pi", h), "pi")
        with self.assertRaises(ValueError):
            ms.resolve_target("the other box", h)

    def test_self_host_key(self):
        self.assertEqual(ms.self_host_key(HOSTS, "raspi"), "pi")
        self.assertEqual(ms.self_host_key(HOSTS, "macbook.local"), "mac")
        self.assertIsNone(ms.self_host_key(HOSTS, "unknown"))

    def test_passthrough_args(self):
        argv = ["claude", "--model", "opus", "--permission-mode", "plan", "do the thing", "--dangerously-skip-permissions"]
        self.assertEqual(ms.passthrough_args(argv),
                         ["--model", "opus", "--permission-mode", "plan", "--dangerously-skip-permissions"])
        self.assertEqual(ms.passthrough_args(["claude", "--model=sonnet"]), ["--model=sonnet"])

    def test_map_destination(self):
        f = ms.map_destination
        self.assertEqual(f("/home/u/projects/app", "/home/u", "/Users/t", "/Users/t/projects"),
                         ("/Users/t/projects/app", "copy"))
        self.assertEqual(f("/home/u/notes/x", "/home/u", "/Users/t", "/Users/t/projects"), ("/Users/t/notes/x", "copy"))
        self.assertEqual(f("/opt/data/x", "/home/u", "/Users/t", "/Users/t/projects"), ("/Users/t/projects/x", "copy"))
        self.assertEqual(f("/mnt/s/job1", "/home/u", "/Users/t", "/Users/t/projects", shared="/mnt/s"),
                         ("/Users/t/shared/job1", "shared"))

    def test_free_destination(self):
        sid = "1a2b3c4d-0000"
        f = lambda dst, taken, **kw: ms.free_destination(dst, sid, lambda p: "nonempty" if p in taken else "missing", **kw)
        self.assertEqual(f("/x/app", []), ("/x/app", False))
        self.assertEqual(f("/x/app", ["/x/app"]), ("/x/app-mv-1a2b3c4d", True))
        self.assertEqual(f("/x/app", ["/x/app"], into_existing=True), ("/x/app", False))
        self.assertEqual(f("/x/app", ["/x/app", "/x/app-mv-1a2b3c4d"]), ("/x/app-mv-1a2b3c4d-2", True))
        self.assertEqual(f("/x/app-mv-1a2b3c4d", ["/x/app-mv-1a2b3c4d"]), ("/x/app-mv-1a2b3c4d-2", True))
        with self.assertRaises(RuntimeError):  # an unreachable target is never "free"
            ms.free_destination("/x/app", sid, lambda p: "unknown")


class ChooseProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TMP_BASE)
        self.home = os.path.realpath(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_repo_root_from_subdir(self):
        repo = Path(self.home, "projects", "app")
        (repo / "src").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "src" / "a.py").write_text("x")
        p = ms.choose_project(str(repo / "src"), home=self.home)
        self.assertEqual(p["kind"], "repo")
        self.assertEqual(p["path"], str(repo))
        self.assertEqual(p["git"]["untracked"], 1)

    def test_no_repo_is_exactly_cwd(self):
        d = Path(self.home, "shared", "job", "deep")
        d.mkdir(parents=True)
        p = ms.choose_project(str(d), home=self.home)
        self.assertEqual((p["kind"], p["path"]), ("folder", str(d)))  # never the parent

    def test_home_is_transcript_only(self):
        self.assertEqual(ms.choose_project(self.home, home=self.home)["kind"], "none")
        self.assertEqual(ms.choose_project("/tmp", home=self.home)["kind"], "none")


class ShimFlow(unittest.TestCase):
    """plan/go through the real script with fake ssh/hc/rsync and a fake HOME + session."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TMP_BASE)
        self.home = Path(os.path.realpath(self.tmp.name))
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.proj = self.home / "projects" / "app"
        self.proj.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        (self.proj / "notes.txt").write_text("secret word: tangerine\n")
        sess = self.home / ".claude" / "sessions"
        sess.mkdir(parents=True)
        self.pid = os.getpid()
        (sess / f"{self.pid}.json").write_text(json.dumps(
            {"pid": self.pid, "sessionId": self.sid, "cwd": str(self.proj), "status": "busy"}))
        enc = "".join(c if c.isalnum() else "-" for c in str(self.proj))
        tdir = self.home / ".claude" / "projects" / enc
        tdir.mkdir(parents=True)
        (tdir / f"{self.sid}.jsonl").write_text(json.dumps(
            {"type": "user", "sessionId": self.sid, "cwd": str(self.proj),
             "message": {"role": "user", "content": "hi"}}) + "\n")
        self.log = self.home / "calls.log"
        install_machines(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def run_ms(self, *args, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("HC_", "CLAUDE"))}
        e.update(HOME=str(self.home), CLAUDE_PID=str(self.pid), MOVE_SESSION_SHIMS=str(TESTS / "shims"),
                 MOVE_SESSION_DRY="1", SHIM_LOG=str(self.log), MOVE_SESSION_STATE_DIR=str(self.home / "state"))
        e.update(env)
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e,
                              cwd=str(self.proj), timeout=120)

    def test_plan_repo(self):
        r = self.run_ms("plan", "devbox")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PLAN OK", r.stdout)
        self.assertIn(f"Project:   {self.proj}  ──▶  /Users/tester/projects/app", r.stdout)

    def test_plan_existing_target_dir_renamed(self):
        r = self.run_ms("plan", "mac", SHIM_DIR_TAKEN="/Users/tester/projects/app")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("/Users/tester/projects/app-mv-11111111", r.stdout)
        r2 = self.run_ms("plan", "mac", "--into-existing", SHIM_DIR_STATE="nonempty")
        self.assertNotIn("-mv-", r2.stdout)

    def test_logged_out_target_blocks(self):
        r = self.run_ms("plan", "mac", SHIM_LOGIN="no")
        self.assertEqual(r.returncode, 1)
        self.assertIn("claude auth login", r.stdout)

    def test_ssh_failure_blocks_and_changes_nothing(self):
        r = self.run_ms("go", "devbox", SHIM_SSH_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT MOVED", r.stdout)
        self.assertIn("--transcript-only", r.stdout)
        calls = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn("hc kill", calls)
        self.assertFalse([ln for ln in calls.splitlines() if ln.startswith("rsync ")])

    def test_missing_claude_on_target_blocks(self):
        r = self.run_ms("plan", "devbox", SHIM_TARGET_CLAUDE="")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[FAIL] claude on target", r.stdout)

    def test_version_mismatch_warns(self):
        r = self.run_ms("plan", "devbox", SHIM_TARGET_VERSION="0.0.1 (Claude Code)")
        self.assertIn("[WARN] same claude version", r.stdout)

    def test_unknown_target(self):
        r = self.run_ms("plan", "server-x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown target", r.stdout)

    def test_no_machines_configured(self):
        (self.home / ".config" / "agent-machines" / "machines.toml").unlink()
        r = self.run_ms("plan", "devbox")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no machines configured", r.stdout)

    def test_hosts_json_wins_over_machines_toml(self):
        cfg = self.home / ".config" / "move-session"
        cfg.mkdir()
        (cfg / "hosts.json").write_text(json.dumps({"hosts": {"devbox": {"ssh": "other-alias", "hc": "devbox"}}}))
        self.run_ms("plan", "devbox")
        self.assertIn("other-alias", self.log.read_text())

    def test_go_dry_does_not_start_worker(self):
        r = self.run_ms("go", "devbox")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DRY: would start worker", r.stdout)


class CodexPure(unittest.TestCase):
    def test_passthrough_codex(self):
        argv = ["codex", "-m", "gpt-5.5", "--sandbox", "workspace-write", "-a", "never", "fix it", "--search", "--yolo"]
        self.assertEqual(ms.passthrough_args(argv, "codex"),
                         ["-m", "gpt-5.5", "--sandbox", "workspace-write", "-a", "never", "--search", "--yolo"])
        self.assertEqual(ms.passthrough_args(["codex", "--model=o4"], "codex"), ["--model=o4"])
        self.assertEqual(ms.passthrough_args(["bash", "-c", "export X=1; codex"], "codex"), [])
        self.assertEqual(ms.passthrough_args(["env", "A=1", "/usr/bin/claude", "--model", "opus"]), ["--model", "opus"])

    def test_rewrite_paths_longest_first(self):
        t = json.dumps({"cwd": "/home/u/projects/app", "f": "/home/u/notes.md", "x": "/home/ud"})
        out = json.loads(ms.rewrite_paths(t, [("/home/u/projects/app", "/Users/t/projects/app"),
                                              ("/home/u/", "/Users/t/")]))
        self.assertEqual(out, {"cwd": "/Users/t/projects/app", "f": "/Users/t/notes.md", "x": "/home/ud"})

    def test_codex_turn_done(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", dir=TMP_BASE, delete=False) as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
        self.assertFalse(ms.codex_turn_done(f.name))
        with open(f.name, "a") as g:
            g.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
        self.assertTrue(ms.codex_turn_done(f.name))
        os.unlink(f.name)


class CodexFlow(unittest.TestCase):
    """A Codex session: CODEX_THREAD_ID + rollout under $HOME/.codex/sessions; fake ssh/hc/rsync."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TMP_BASE)
        self.home = Path(os.path.realpath(self.tmp.name))
        self.tid = "01a27551-c85a-7ba2-a96b-c0a95ff07160"
        self.proj = self.home / "projects" / "app"
        self.proj.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.proj)], check=True)
        (self.proj / "notes.txt").write_text("secret word: tangerine\n")
        d = self.home / ".codex" / "sessions" / "2026" / "12" / "14"
        d.mkdir(parents=True)
        self.roll = d / f"rollout-2026-12-14T17-10-23-{self.tid}.jsonl"
        self.roll.write_text("".join(json.dumps(o) + "\n" for o in [
            {"type": "session_meta", "payload": {"id": self.tid, "cwd": str(self.proj), "history_mode": "paginated"}},
            {"type": "turn_context", "payload": {"cwd": str(self.proj)}},
            {"type": "response_item", "payload": {"type": "message", "content": f"see {self.proj}/notes.txt"}},
            {"type": "event_msg", "payload": {"type": "task_complete"}}]))
        self.log = self.home / "calls.log"
        install_machines(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def run_ms(self, *args, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("HC_", "CLAUDE", "CODEX"))}
        e.update(HOME=str(self.home), CODEX_THREAD_ID=self.tid, MOVE_SESSION_SHIMS=str(TESTS / "shims"),
                 MOVE_SESSION_DRY="1", SHIM_LOG=str(self.log), MOVE_SESSION_STATE_DIR=str(self.home / "state"))
        e.update(env)
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e,
                              cwd=str(self.proj), timeout=120)

    def test_find_codex_session(self):
        s = ms.find_session({"CODEX_THREAD_ID": self.tid, "CODEX_HOME": str(self.home / ".codex")})
        self.assertEqual((s["agent"], s["sid"], s["cwd"], s["rollout"]), ("codex", self.tid, str(self.proj), str(self.roll)))

    def test_codex_plan(self):
        r = self.run_ms("plan", "devbox")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[PASS] session found: codex", r.stdout)
        self.assertIn("[PASS] codex on target", r.stdout)
        self.assertIn(f"codex resume {self.tid} in /Users/tester/projects/app on devbox", r.stdout)
        self.assertIn("rsync dry run: 1 files to copy", r.stdout)
        self.assertIn("PLAN OK", r.stdout)

    def test_codex_sandbox_without_network_blocks(self):
        r = self.run_ms("go", "devbox", CODEX_SANDBOX_NETWORK_DISABLED="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("escalated permissions", r.stdout)
        self.assertIn("NOT MOVED", r.stdout)

    def test_codex_missing_on_target_blocks(self):
        r = self.run_ms("plan", "devbox", SHIM_TARGET_CODEX="")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[FAIL] codex on target", r.stdout)

    def test_codex_move_writes_rewritten_rollout(self):
        calls = []

        def fake_run(cmd, timeout=30, input_text=None, env=None):
            calls.append((cmd, input_text))
            return 0, "", ""
        pf = {"info": {"session": {"agent": "codex", "sid": self.tid, "cwd": str(self.proj), "rollout": str(self.roll)},
                       "hc": "devbox", "ssh": "devbox", "mode": "copy", "project": {"path": str(self.proj)},
                       "dst_project": "/Users/t/projects/app", "dst_cwd": "/Users/t/projects/app",
                       "remote": {"home": "/Users/t", "codex_home": "/Users/t/.codex"}}}
        old_run, old_home = ms.run, os.environ.get("HOME")
        ms.run, os.environ["HOME"] = fake_run, str(self.home)
        try:
            ms.codex_move(pf, transcript_only=False)
        finally:
            ms.run = old_run
            os.environ["HOME"] = old_home
        cmds = [" ".join(c) for c, _ in calls]
        self.assertTrue(any(c.startswith("rsync -a") and c.endswith("devbox:/Users/t/projects/app/") for c in cmds), cmds)
        write = [(c, t) for c, t in calls if c[:3] == ["hc", "file", "write"]]
        self.assertEqual(write[0][0][-1], f"/Users/t/.codex/sessions/2026/12/14/{self.roll.name}")
        text = write[0][1]
        self.assertNotIn(str(self.proj), text)
        self.assertIn('"cwd": "/Users/t/projects/app"', text)
        self.assertIn("see /Users/t/projects/app/notes.txt", text)
        self.assertTrue(any("trust_level" in c for c in cmds))

    def test_codex_resume_cmd(self):
        pf = {"info": {"session": {"agent": "codex", "sid": self.tid},
                       "terminal": {"argv": ["codex", "-m", "gpt-5.5", "old prompt"]}}}
        self.assertEqual(ms.resume_cmd(pf, "note"), ["codex", "resume", "-m", "gpt-5.5", self.tid, "note"])
        pf["info"]["terminal"]["fg_argv"] = ["codex", "-m", "gpt-6", "x"]
        self.assertEqual(ms.resume_cmd(pf), ["codex", "resume", "-m", "gpt-6", self.tid])
        pf["info"]["remote"] = {"codex_no_daemon": "yes"}
        self.assertEqual(ms.resume_cmd(pf)[:3], ["codex", "resume", "--no-daemon"])

    def test_codex_copy_counts_only_with_the_conversation_open(self):
        """A login or update screen is a live codex as well: it must not end the original."""
        pf = {"info": {"session": {"agent": "codex", "sid": self.tid}, "hc": "pi"}}
        real = ms.hc_terminal, ms.run, ms.time.sleep
        try:
            ms.time.sleep = lambda s: real[2](0.01)
            ms.hc_terminal = lambda tid=None: {"state": "live", "status": status, "fg_argv": ["codex"], "fg_pid": 7}
            ms.run = lambda cmd, **kw: (0 if opened and "exec" in cmd else 1, "", "")
            for status, opened, good in ((None, False, False), (None, True, True), ("idle", False, True)):
                if good:
                    ms.confirm_copy(pf, "pi/t9", timeout=5)
                else:
                    with self.assertRaises(ms.MoveError):
                        ms.confirm_copy(pf, "pi/t9", timeout=0.3)
        finally:
            ms.hc_terminal, ms.run, ms.time.sleep = real


if __name__ == "__main__":
    unittest.main()
