"""Unit tests for wake-host. Nothing leaves the machine: probes hit 127.0.0.1, packets are never sent.
Run: python3 -m unittest discover -s plugins/wake-host/tests"""
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "wake-host" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import agent_machines as am  # noqa: E402
import wake_host as wh  # noqa: E402

FAKE_MAC = "02:00:00:00:00:01"


def closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(probe: str, me_sender: bool = False, relay: str = "", extra: str = "") -> str:
    return (f'[wake.mac]\nmac = "{FAKE_MAC}"\nprobe = ["{probe}"]\n'
            f'probe_timeout_s = 1\nrounds = 1\nround_wait_s = 1\npoll_s = 0.2\nsettle_s = 1\n'
            f'lan = ["ip:192.0.2.1"]\nsenders = [{"\"pi\"" if me_sender else ""}]\n{extra}'
            + (f'[wake.mac.relay]\npi = {relay}\n' if relay else ""))


def run(cmd, cfg_text, me="pi"):
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "m.toml"
        # state_dir must sit inside [wake.mac]
        text = (TESTS / "machines.toml").read_text() + cfg_text.replace("[wake.mac]\n", f'[wake.mac]\nstate_dir = "{d}/state"\n', 1)
        cfg.write_text(text)
        env = {**os.environ, "AGENT_MACHINES_CONFIG": str(cfg), "AGENT_MACHINES_SELF": me, "WAKE_HOST_NO_SEND": "1"}
        return subprocess.run([sys.executable, str(SCRIPTS / "wake_host.py"), *cmd, "mac"], capture_output=True,
                              text=True, env=env, timeout=60)


class Pure(unittest.TestCase):
    def test_magic_packet(self):
        pkt = wh.magic_packet("02-00-00-00-00-01")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:12], bytes.fromhex("020000000001"))

    def test_bad_mac(self):
        with self.assertRaises(am.ConfigError):
            wh.normalise_mac("nope")

    def test_short_mac_hides_most(self):
        self.assertEqual(wh.short_mac("02:00:00:00:ab:cd"), "…:ab:cd")

    def test_relay_argv(self):
        s = {**wh.WAKE_DEFAULTS, "relay": {"devbox": ["ssh", "pi-wake", "{verb}"], "*": "hc exec --on pi w {verb}"}}
        self.assertEqual(wh.relay_argv(s, "devbox"), ["ssh", "pi-wake", "wake"])
        self.assertEqual(wh.relay_argv(s, "other"), ["hc", "exec", "--on", "pi", "w", "wake"])
        self.assertIsNone(wh.relay_argv({**wh.WAKE_DEFAULTS}, "devbox"))


class Commands(unittest.TestCase):
    def setUp(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.open_port = self.srv.getsockname()[1]

    def tearDown(self):
        self.srv.close()

    def test_status_awake_and_asleep(self):
        self.assertEqual(run(["status"], config(f"tcp:127.0.0.1:{self.open_port}")).returncode, 0)
        p = run(["status"], config(f"tcp:127.0.0.1:{closed_port()}"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("NOT ANSWERING", p.stdout)
        self.assertNotIn("would send", p.stdout)

    def test_wake_when_awake_sends_nothing(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{self.open_port}", me_sender=True))
        self.assertEqual(p.returncode, 0)
        self.assertIn("nothing sent", p.stdout)
        self.assertNotIn("would send", p.stdout)

    def test_answering_sender_still_runs_the_full_wake_hook(self):
        # Port 22 at the LAN address is closed here, so it goes on to the packets: it did not stop at the open probe.
        p = run(["wake"], config(f"tcp:127.0.0.1:{self.open_port}", me_sender=True, extra='hook = { user = "x" }\n'))
        self.assertIn("maybe only in a dark wake", p.stdout)
        self.assertNotIn("nothing sent", p.stdout)

    def test_answering_relay_still_relays_with_a_hook(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{self.open_port}", relay='["echo", "relayed", "{verb}"]',
                                 extra='hook = { user = "x" }\n'))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("relay: relayed wake", p.stdout)

    def test_answering_but_failed_relay_is_not_awake(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{self.open_port}", relay='["false"]',
                                 extra='hook = { user = "u", key = "k" }\n'))
        self.assertEqual(p.returncode, wh.EXIT_DOWN, p.stdout)
        self.assertIn("relay failed", p.stderr)

    def test_answering_with_a_hook_but_no_route_is_awake(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{self.open_port}", extra='hook = { user = "x" }\n'))
        self.assertEqual(p.returncode, 0)
        self.assertIn("nothing sent", p.stdout)

    def test_sender_sends_rounds_then_fails(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{closed_port()}", me_sender=True))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("would send 102-byte packet for …:00:01", p.stdout)

    def test_relay_runs_then_waits(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{closed_port()}", relay='["echo", "relayed", "{verb}"]'))
        self.assertEqual(p.returncode, 1)
        self.assertIn("relay: relayed wake", p.stdout)

    def test_no_route(self):
        p = run(["wake"], config(f"tcp:127.0.0.1:{closed_port()}"))
        self.assertEqual(p.returncode, 4)
        self.assertIn("NO ROUTE", p.stderr)

    def test_self_and_unconfigured(self):
        self.assertEqual(run(["wake"], config("tcp:127.0.0.1:1"), me="mac").returncode, 0)
        p = run(["status"], "")  # mac has wake = "mac" but there is no [wake.mac] table
        self.assertEqual(p.returncode, 2)
        self.assertIn("no [wake.mac]", p.stderr)


if __name__ == "__main__":
    unittest.main()
