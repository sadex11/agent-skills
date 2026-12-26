"""Whole moves with real git, rsync and claude-move. The "other machine" is a second HOME on this one: a fake ssh runs
the command there, and a fake hc keeps terminals in a JSON file and logs every call. Nothing leaves the machine."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPT = TESTS.parent / "skills" / "move-session" / "scripts" / "move_session.py"
TMP_BASE = Path.home() / ".cache" / "move-session-tests"
TMP_BASE.mkdir(parents=True, exist_ok=True)
SID = "11111111-2222-3333-4444-555555555555"

SSH = r'''#!/bin/sh
echo "ssh $*" >> "$FAKE/calls.log"
while [ $# -gt 0 ]; do case "$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac; done
shift
export HOME="$FAKE_TARGET_HOME"
cd "$HOME" && exec sh -c "$*"
'''

HC = r'''#!%s
import json, os, signal, subprocess, sys
F = os.environ["FAKE"]; args = sys.argv[1:]
open(F + "/calls.log", "a").write("hc " + " ".join(args) + "\n")
db = json.load(open(F + "/hc.json"))
save = lambda: json.dump(db, open(F + "/hc.json", "w"))
opt = lambda n: args[args.index(n) + 1] if n in args else None
cmd = args[0]
if cmd == "machine": print('{"machines":[]}')
elif cmd == "ls": print(json.dumps({"terminals": [{"address": a} for a in db]}))
elif cmd == "get":
    t = db.get(args[1])
    if not t: sys.exit(3)
    print(json.dumps({"address": args[1], **t}))
elif cmd == "run" and "--on" not in args:
    subprocess.Popen(args[args.index("--") + 1:], start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print('{"address":"w1"}')
elif cmd == "run":
    if os.environ.get("FAKE_RUN_FAILS"): sys.exit(1)
    argv = args[args.index("--") + 1:]
    addr = opt("--on") + "/t9"
    db[addr] = {"state": "live", "status": {"state": os.environ.get("FAKE_COPY_STATUS", "idle")}, "keep": True,
                "foreground": {"pid": 4242, "argv": argv[3:]}, "pid": 4242, "labels": {}, "argv": argv}
    save()
    d = os.environ["FAKE_TARGET_HOME"] + "/.claude/sessions"; os.makedirs(d, exist_ok=True)
    json.dump({"sessionId": os.environ.get("FAKE_COPY_SID") or argv[argv.index("--resume") + 1], "status": "idle"},
              open(d + "/4242.json", "w"))
    extra = os.environ.get("FAKE_TYPED_DURING_COPY")
    if extra: open(extra, "a").write(json.dumps({"type": "user", "uuid": "new"}) + "\n")
    print(json.dumps({"address": addr}))
elif cmd == "exec":
    rest = args[args.index("--on") + 2:]
    h = os.environ["FAKE_TARGET_HOME"]
    sys.exit(subprocess.run(rest, cwd=h, env={**os.environ, "HOME": h}).returncode)
elif cmd == "kill":
    t = db.get(args[1])
    if os.environ.get("FAKE_KILL_FAILS") == args[1]: sys.exit(1)
    if t and "/" not in args[1]: os.kill(t["foreground"]["pid"], signal.SIGKILL)
    if t: t["state"] = "finished"; save()
elif cmd == "keep":
    a = args[-1]
    if a in db: db[a]["keep"] = "--off" not in args; save()
''' % sys.executable


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                          capture_output=True, text=True).stdout


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TMP_BASE)
        base = Path(os.path.realpath(self.tmp.name))
        self.home, self.there, self.fake = base / "here", base / "there", base / "fake"
        for d in (self.home / "projects", self.there / "projects", self.there / ".local/bin", self.fake / "bin"):
            d.mkdir(parents=True)
        (self.there / ".claude.json").write_text("{}")
        for path, text in ((self.fake / "bin/ssh", SSH), (self.fake / "bin/hc", HC),
                           (self.fake / "bin/claude", "#!/bin/sh\necho '9.9.9 (Claude Code)'\n"),
                           (self.there / ".local/bin/claude", "#!/bin/sh\necho '9.9.9 (Claude Code)'\n")):
            path.write_text(text)
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.app = self.home / "projects" / "app"
        self.app.mkdir()
        git(self.app, "init", "-q", "-b", "main")
        (self.app / "a.txt").write_text("one\n")
        (self.app / "gone.txt").write_text("x\n")
        (self.app / ".gitignore").write_text(".env\n")
        git(self.app, "add", "-A")
        git(self.app, "commit", "-qm", "first")
        cfg = self.home / ".config" / "move-session"
        cfg.mkdir(parents=True)
        (cfg / "hosts.json").write_text(json.dumps({"hosts": {
            "devbox": {"ssh": "devbox", "hc": "devbox", "hostnames": ["devbox-host"], "aliases": []}}}))
        self.source = subprocess.Popen(["sleep", "600"])
        threading.Thread(target=self.source.wait, daemon=True).start()  # reap it, or it stays as a zombie

    def tearDown(self):
        self.source.kill()
        self.source.wait()
        self.tmp.cleanup()

    def session(self, cwd, status="idle", helper=None):
        """A session in terminal t1, whose process is a sleep."""
        cwd = Path(cwd)
        (self.home / ".claude/sessions").mkdir(parents=True, exist_ok=True)
        (self.home / f".claude/sessions/{self.source.pid}.json").write_text(json.dumps(
            {"pid": self.source.pid, "sessionId": SID, "cwd": str(cwd), "status": status, "version": "9.9.9"}))
        enc = "".join(c if c.isalnum() else "-" for c in str(cwd))
        d = self.home / ".claude/projects" / enc
        d.mkdir(parents=True, exist_ok=True)
        self.transcript = d / f"{SID}.jsonl"
        self.transcript.write_text(json.dumps({"type": "user", "uuid": "u1", "sessionId": SID, "cwd": str(cwd), "message":
                                               {"role": "user", "content": f"look at {cwd}/a.txt"}}) + "\n")
        db = {"t1": {"state": "live", "status": {"state": "idle"}, "keep": True, "name": "work", "pid": self.source.pid,
                     "labels": {"herdr.space": "sp1"}, "argv": ["/bin/zsh"],
                     "foreground": {"pid": self.source.pid, "argv": ["claude", "--model", "opus", "old prompt"]}}}
        if helper:
            db["t2"] = {"state": "live", "parent": "t1", "name": "tests", **helper}
        (self.fake / "hc.json").write_text(json.dumps(db))

    def ms(self, *args, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("HC_", "CLAUDE", "CODEX", "MOVE_SESSION", "XDG"))}
        e.update(HOME=str(self.home), PATH=f"{self.fake}/bin:{e['PATH']}", FAKE=str(self.fake),
                 FAKE_TARGET_HOME=str(self.there), MOVE_SESSION_STATE_DIR=str(self.home / "state"), **env)
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e, timeout=120)
        self.assertTrue(r.stdout.strip(), r.stderr)
        return json.loads(r.stdout)

    def move(self, *args, **env):
        started = self.ms("go", "devbox", "--terminal", "t1", "--json", *args, **env)
        self.assertTrue(started["ok"], started)
        for _ in range(300):
            st = self.ms("status", "--job", started["job"], "--json", **env)["jobs"][0]
            if st["ok"] is not None:
                return st
            time.sleep(0.2)
        self.fail(f"still running: {st}")

    def calls(self):
        return (self.fake / "calls.log").read_text().splitlines()

    def assert_original_untouched(self):
        self.assertIsNone(self.source.poll(), "the original was stopped")
        self.assertNotIn("hc kill t1", self.calls())

    # ---- a move that works
    def test_repo_arrives_whole_and_the_original_stops_last(self):
        (self.app / "a.txt").write_text("two\n")
        (self.app / "new.txt").write_text("n\n")
        (self.app / ".env").write_text("K=1\n")
        self.session(self.app)
        st = self.move("--label", "herdr.space=spX", "--label", "herdr.tab=tbX")
        self.assertEqual((st["ok"], st["step"], st["address"], st["error"], st["warning"]), (True, "done", "devbox/t9", None, None))
        dst = self.there / "projects/app"
        self.assertEqual(st["dst_cwd"], str(dst))
        self.assertEqual(git(dst, "status", "--porcelain"), git(self.app, "status", "--porcelain"))
        self.assertEqual((dst / ".env").read_text(), "K=1\n")
        moved = next((self.there / ".claude/projects").glob(f"*/{SID}.jsonl")).read_text()
        self.assertIn(f"look at {dst}/a.txt", moved)
        self.assertIsNotNone(self.source.wait(5))
        c = self.calls()
        at = lambda start: next(n for n, x in enumerate(c) if x.startswith(start))
        run = c[at("hc run --json --bg --no-parent --keep")]
        self.assertIn("--label herdr.space=spX --label herdr.tab=tbX", run)
        self.assertTrue(run.endswith(f"claude --resume {SID} --model opus"), run)  # flags kept, no prompt
        self.assertLess(at("hc exec --on devbox cat .claude/sessions/4242.json"), at("hc kill t1"))
        self.assertLess(at("hc keep --off t1"), at("hc kill t1"))
        self.assertLess(at("hc kill t1"), at("hc send devbox/t9"))
        self.assertIn("wait for the user", c[at("hc send devbox/t9")])

    # ---- every way it can fail before the stop
    def test_a_failure_at_any_step_leaves_the_original_running(self):
        for step in ("waiting", "copying", "starting", "confirming", "stopping"):
            with self.subTest(step):
                self.session(self.app)
                (self.fake / "calls.log").write_text("")
                st = self.move(MOVE_SESSION_FAIL_AT=step)
                self.assertEqual((st["ok"], st["step"], st["stopped"], st["address"]), (False, "failed", False, None))
                self.assertIn(step, st["error"])
                self.assert_original_untouched()
                self.assertEqual("hc kill devbox/t9" in self.calls(), step in ("confirming", "stopping"))

    def test_the_copy_must_be_the_same_session_and_ready(self):
        for env, why in (({"FAKE_COPY_SID": "other"}, "another session"), ({"FAKE_COPY_STATUS": "blocked"}, "is blocked"),
                         ({"FAKE_RUN_FAILS": "1"}, "could not start")):
            with self.subTest(why):
                self.session(self.app)
                st = self.move(**env)
                self.assertFalse(st["ok"])
                self.assertIn(why, st["error"])
                self.assert_original_untouched()

    def test_an_original_that_cannot_be_stopped_wins(self):
        self.session(self.app)
        st = self.move(FAKE_KILL_FAILS="t1")
        self.assertEqual((st["ok"], st["error"]), (False, "could not stop the original"))
        self.assertIsNone(self.source.poll())
        self.assertIn("hc kill devbox/t9", self.calls())
        self.assertTrue(json.loads((self.fake / "hc.json").read_text())["t1"]["keep"])

    def test_new_work_in_the_original_cancels_the_move(self):
        self.session(self.app)
        st = self.move(FAKE_TYPED_DURING_COPY=str(self.transcript))
        self.assertIn("new work", st["error"])
        self.assert_original_untouched()
        self.assertIn("hc kill devbox/t9", self.calls())

    def test_cancel(self):
        self.session(self.app, status="busy")
        job = self.ms("go", "devbox", "--terminal", "t1", "--json", "--when-idle")["job"]
        again = self.ms("go", "devbox", "--terminal", "t1", "--json", "--when-idle")
        self.assertIn("no other move of this session", [c["check"] for c in again["checks"] if not c["ok"]])
        self.assertTrue(self.ms("cancel", job, "--json")["ok"])
        for _ in range(50):
            st = self.ms("status", "--job", job, "--json")["jobs"][0]
            if st["ok"] is not None:
                break
            time.sleep(0.2)
        self.assertEqual(st["step"], "cancelled")
        self.assert_original_untouched()
        self.assertFalse(self.ms("cancel", job, "--json")["ok"])

    # ---- refused before anything starts
    def refused(self, *args):
        r = self.ms("plan", "devbox", "--terminal", "t1", "--json", *args)
        self.assertFalse(r["ok"])
        return {c["check"]: c["detail"] for c in r["checks"] if c["level"] == "block"}

    def test_refusals(self):
        self.session(self.app, status="waiting")
        self.assertIn("answer it first", self.refused("--when-idle")["session is idle"])
        self.session(self.app, status="busy")
        self.assertIn("working", self.refused()["session is idle"])
        self.session(self.app, helper={"die_with_parent": True})
        self.assertIn("tests", self.refused()["no running helpers"])
        self.session(self.app, helper={"die_with_parent": False})
        self.assertTrue(self.ms("plan", "devbox", "--terminal", "t1", "--json")["ok"])
        self.assertIn("session found", {c["check"] for c in
                                        self.ms("plan", "devbox", "--terminal", "t7", "--json")["checks"] if not c["ok"]})

    # ---- git worktrees
    def clone_there(self):
        subprocess.run(["git", "clone", "-q", str(self.app), str(self.there / "projects/app")], check=True)

    def test_repo_the_target_already_has_arrives_as_a_worktree(self):
        self.clone_there()
        other = self.there / "projects/app"
        (other / "a.txt").write_text("someone else's edit\n")
        (self.app / "b.txt").write_text("b\n")
        git(self.app, "add", "-A")
        git(self.app, "commit", "-qm", "only here")
        (self.app / "a.txt").write_text("two\n")
        (self.app / "gone.txt").unlink()
        self.session(self.app)
        st = self.move()
        self.assertTrue(st["ok"], st)
        dst = self.there / "projects/app-mv-11111111"
        self.assertEqual(st["dst_cwd"], str(dst))
        self.assertEqual(git(dst, "rev-parse", "HEAD"), git(self.app, "rev-parse", "HEAD"))
        self.assertEqual(git(dst, "status", "--porcelain"), git(self.app, "status", "--porcelain"))
        self.assertEqual(git(dst, "branch", "--show-current").strip(), "main-mv-11111111")
        self.assertEqual((other / "a.txt").read_text(), "someone else's edit\n")
        self.assertEqual(git(other, "log", "--format=%s", "main").split("\n")[0], "first")
        self.assertEqual(git(other, "for-each-ref", "refs/move-session"), "")

    def test_branch_suffixes_do_not_pile_up(self):
        git(self.app, "checkout", "-q", "-b", "main-mv-11111111")
        self.clone_there()
        self.session(self.app)
        st = self.move()
        self.assertTrue(st["ok"], st)
        self.assertEqual(git(st["dst_cwd"], "branch", "--show-current").strip(), "main-mv-11111111-2")

    def linked(self):
        w = self.app / ".wt" / "feat"
        git(self.app, "worktree", "add", "-q", "-b", "feat", str(w))
        (w / "a.txt").write_text("feat\n")
        (w / "u.txt").write_text("u\n")
        self.session(w)
        return w

    def test_linked_worktree_with_the_repo_there(self):
        self.clone_there()
        w = self.linked()
        st = self.move()
        self.assertTrue(st["ok"], st)
        dst = self.there / "projects/app/.wt/feat"
        self.assertEqual(st["dst_cwd"], str(dst))
        self.assertEqual(git(dst, "branch", "--show-current").strip(), "feat")
        self.assertEqual(git(dst, "status", "--porcelain"), git(w, "status", "--porcelain"))
        self.assertIn(str(dst), git(self.there / "projects/app", "worktree", "list"))

    def test_linked_worktree_without_the_repo_there(self):
        git(self.app, "remote", "add", "origin", "https://example.com/app.git")
        w = self.linked()
        st = self.move()
        self.assertTrue(st["ok"], st)
        dst = Path(st["dst_cwd"])
        self.assertTrue((dst / ".git").is_dir())
        self.assertEqual(git(dst, "branch", "--show-current").strip(), "feat")
        self.assertEqual(git(dst, "remote", "get-url", "origin").strip(), "https://example.com/app.git")
        self.assertEqual(git(dst, "status", "--porcelain"), git(w, "status", "--porcelain"))

    def test_other_worktrees_inside_the_checkout_stay_here(self):
        self.linked()
        self.transcript.unlink()  # one session, one transcript: with two, claude-move takes the newer
        self.session(self.app)
        st = self.move()
        self.assertTrue(st["ok"], st)
        self.assertFalse((self.there / "projects/app/.wt/feat").exists())


if __name__ == "__main__":
    unittest.main()
