import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import control

ROOT = Path(__file__).resolve().parents[1]


class ControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.project = Path(tmp.name) / "run", Path(tmp.name) / "project"
        self.root.mkdir()
        self.project.mkdir()
        self.calls, self.commands = [], []
        self.states = {"ffa": "running", "duel": "exited", "redis": "running"}
        self.failure = None
        self.result = SimpleNamespace(returncode=0, stderr="")

        def docker(method, path, body=None, timeout=60):
            if self.failure:
                raise control.DockerError(self.failure)
            if method == "GET":
                return [{"Id": name + "-id", "State": state, "Labels": {"com.docker.compose.service": name}}
                        for name, state in self.states.items()]
            self.calls.append((path, body))

        def run(command, **options):
            self.commands.append((command, options["cwd"]))
            return self.result

        for change in (patch.object(control, "PROJECT", self.project), patch.object(control, "docker", docker),
                       patch.object(control.subprocess, "run", run),
                       patch.object(control.os, "chown", lambda *args: None, create=True)):
            change.start()
            self.addCleanup(change.stop)
        self.control = control.Control(self.root, 1000)

    def ask(self, *requests):
        """Send requests, carry out the accepted ones and return their results."""
        for request in requests:
            self.control.request(request)
        done = len(self.control.log)
        with self.assertLogs(level="INFO"):
            control.logging.info("start")
            while not self.control.queue.empty():
                self.control.carry_out(*self.control.queue.get())
        return [(e["action"], e["port"], e["error"]) for e in list(self.control.log)[done:]]

    def snapshot(self):
        self.control.publish()
        return json.loads((self.root / "servers.json").read_bytes())

    def test_actions(self):
        self.assertEqual(self.ask(b"restart 27960"), [("restart", 27960, None)])
        self.assertEqual(self.calls, [("/containers/ffa-id/restart", None)])
        del self.calls[:]
        # A stopped server must stay stopped after a reboot.
        self.assertEqual(self.ask(b"stop 27960"), [("stop", 27960, None)])
        self.assertEqual(self.calls, [("/containers/ffa-id/update", {"RestartPolicy": {"Name": "unless-stopped"}}),
                                      ("/containers/ffa-id/stop", None)])
        del self.calls[:]
        self.assertEqual(self.ask(b"start 27962"), [("start", 27962, None)])
        self.assertEqual((self.calls, self.commands), ([("/containers/duel-id/start", None)], []))

    def test_missing_settings(self):
        for name in ("access.txt", "tdm/secret.cfg"):
            (action, port, error), = self.ask(b"start 27963")
            self.assertIn(name + " is missing", error)
            (self.project / name).parent.mkdir(exist_ok=True)
            (self.project / name).touch()
        self.assertEqual(self.commands, [])
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, None)])

    def test_server_without_container(self):
        (self.project / "tdm").mkdir()
        for name in ("access.txt", "tdm/secret.cfg"):
            (self.project / name).touch()
        self.assertEqual(self.ask(b"stop 27963"), [("stop", 27963, None)])
        self.assertEqual((self.calls, self.commands), ([], []))
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, None)])
        (command, folder), = self.commands
        self.assertEqual((command[-1], folder), ("tdm", self.project))
        self.assertIn("--no-recreate", command)
        self.result = SimpleNamespace(returncode=1, stderr="pulling\nport is already allocated\n")
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, "port is already allocated")])

    def test_unknown_requests_are_ignored(self):
        self.assertEqual(self.ask(b"", b"\xff", b"stop", b"stop redis", b"stop 6379", b"stop 27960 27961", b"stop  27960",
                                  b"stop 27960\n", b"kill 27960", b"STOP 27960", b"start ../27960", b"restart 027960"), [])
        self.assertEqual((self.calls, self.commands), ([], []))

    def test_busy_server_takes_no_second_request(self):
        self.control.request(b"restart 27960")
        self.control.request(b"stop 27960")
        self.control.request(b"start 27962")
        self.assertEqual({port: action for port, (action, _) in self.snapshot()["busy"].items()},
                         {"27960": "restart", "27962": "start"})
        self.assertEqual(self.ask(), [("restart", 27960, None), ("start", 27962, None)])
        self.assertEqual(self.snapshot()["busy"], {})

    def test_snapshot(self):
        data = self.snapshot()
        self.assertEqual(data["states"], {"27960": "running", "27961": "missing", "27962": "exited", "27963": "missing",
                                          "27964": "missing", "27965": "missing"})
        self.assertAlmostEqual(data["time"], time.time(), delta=5)
        self.failure = "Docker is unavailable"
        self.assertEqual(self.ask(b"stop 27960"), [("stop", 27960, "Docker is unavailable")])
        with self.assertNoLogs() if hasattr(self, "assertNoLogs") else self.subTest():
            data = self.snapshot()
        self.assertEqual((data["states"], data["log"][-1]["error"]), ({}, "Docker is unavailable"))
        self.assertEqual([p.name for p in self.root.iterdir()], ["servers.json"])
        if os.name == "posix":
            self.assertEqual((self.root / "servers.json").stat().st_mode & 0o777, 0o640)

    def test_servers_match_the_project(self):
        compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
        found = {}
        for block in re.split(r"\n(?=  \w+:\n)", compose):
            port = re.search(r"NET_PORT=(\d+)", block)
            if port:
                found[int(port[1])] = re.match(r"  (\w+):", block)[1]
        self.assertEqual(control.SERVERS, found)
        sys.path.insert(0, str(ROOT / "monitor"))
        self.addCleanup(sys.path.remove, str(ROOT / "monitor"))
        import monitor
        self.assertEqual(control.SERVERS.keys(), monitor.SERVERS.keys())
        # Every published port is behind the country filter, in both places that name the range.
        first, last = min(found), max(found)
        self.assertEqual(sorted(found), list(range(first, last + 1)))
        self.assertIn(f'GEOBLOCK_PORTS="{first}:{last} {first + 1000}:{last + 1000}"',
                      (ROOT / "geoblock/geoblock.conf").read_text(encoding="utf-8"))
        self.assertIn(f"--dport {first}:{last} ", (ROOT / "geoblock/geoblock.sh").read_text(encoding="utf-8"))
        bases = set()
        for name in found.values():
            bases.add(re.search(r'qlx_redisDatabase "(\d+)"', (ROOT / name / "server.cfg").read_text(encoding="utf-8"))[1])
            self.assertIn(f"\n{name}/secret.cfg\n", (ROOT / ".gitignore").read_text(encoding="utf-8"))
        self.assertEqual(len(bases), len(found))

    def test_group_of_the_panel(self):
        self.assertEqual(control.monitor_gid(), 1000)
        for text, gid in (("# MONITOR_GID=5\n", 1000), ("A=1\nMONITOR_GID=1001\n", 1001), ('MONITOR_GID="7"', 7)):
            (self.project / ".env").write_text(text)
            self.assertEqual(control.monitor_gid(), gid)


if __name__ == "__main__":
    unittest.main()
