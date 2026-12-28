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
        for name in ("access.txt", "servers/tdm/secret.cfg"):
            (action, port, error), = self.ask(b"start 27963")
            self.assertIn(name + " is missing", error)
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).touch()
        self.assertEqual(self.commands, [])
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, None)])

    def test_server_without_container(self):
        (self.project / "servers/tdm").mkdir(parents=True)
        for name in ("access.txt", "servers/tdm/secret.cfg"):
            (self.project / name).touch()
        self.assertEqual(self.ask(b"stop 27963"), [("stop", 27963, None)])
        self.assertEqual((self.calls, self.commands), ([], []))
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, None)])
        (command, folder), = self.commands
        self.assertEqual((command[-1], folder), ("tdm", self.project))
        self.assertIn("--no-recreate", command)
        self.result = SimpleNamespace(returncode=1, stderr="pulling\nport is already allocated\n")
        self.assertEqual(self.ask(b"start 27963"), [("start", 27963, "port is already allocated")])

    FORM = dict(source=27960, name="[Fan] CTF", top="^7Fan \u2605", bottom="^7Moscow", tags="ru", owner="76561198000000001",
                slots=16, join="")
    NEW = dict(rcon="rcon-password", stats="stats-password", private="private-password")

    def create(self, port, **form):
        self.control.log.clear()    # It keeps a limited number of entries.
        (action, _, error), = self.ask(f"create {port} {json.dumps(form)}".encode())
        self.assertEqual(action, "start")
        return error

    def folders(self):
        for name in ("ffa", "ctf", "ca"):
            folder = self.project / "servers" / name
            folder.mkdir(parents=True)
            (folder / "autoexec.cfg").write_text('// set sv_maxClients "8"\nset sv_maxClients "16"\n')
            (folder / "secret.cfg.example").write_bytes((ROOT / "servers" / name / "secret.cfg.example").read_bytes())
        (self.project / "access.txt").touch()
        return [self.project / "servers" / name / "secret.cfg" for name in ("ffa", "ctf", "ca")]

    def test_settings_from_another_server(self):
        origin, target, other = self.folders()
        self.assertIn("servers/ffa/secret.cfg is missing", self.create(27964, **self.FORM))
        self.assertFalse(target.exists())
        text = ('// Names\r\nset zmq_rcon_password "ffa"\nset sv_hostname "[Fan] RU Classic FFA 3"\n'
                'set qlx_serverBrandTopField "^7Fan\'s Server \u2605"\nset sv_tags "ru,ffa,stats"\n'
                'set qlx_owner "76561198000000001"\nset g_password "closed"\nset my_cvar 5\n// set sv_hostname "FFA"')
        origin.write_bytes(text.encode())
        forms = self.snapshot()["forms"]
        self.assertEqual(forms["27964"], dict(slots=16, sources={"27960": dict(
            name="[Fan] RU Classic CTF 3", top="^7Fan's Server \u2605 CTF", bottom="", tags="ru,stats", owner="76561198000000001")}))
        self.assertNotIn("27960", forms)
        self.assertNotIn("closed", json.dumps(forms))
        # Passwords of the other server, the way in is what the form says.
        self.assertIsNone(self.create(27964, **self.FORM))
        self.assertEqual(target.read_bytes().decode(), text.replace("[Fan] RU Classic FFA 3", "[Fan] CTF")
                         .replace("Fan's Server", "Fan").replace("ru,ffa,stats", "ru").replace("closed", "")
                         + '\nset qlx_serverBrandBottomField "^7Moscow"\n')
        self.assertEqual(target.stat().st_mode, origin.stat().st_mode)
        self.assertEqual(origin.read_bytes(), text.encode())
        self.assertEqual(len(self.commands), 1)
        # Settings that exist are not replaced.
        self.assertIn("exists already", self.create(27964, **self.FORM))
        self.assertIn("[Fan] CTF", target.read_text(encoding="utf-8"))
        # A failed attempt leaves no file behind.
        with patch.object(control.os, "chown", side_effect=PermissionError("no"), create=True):
            self.assertEqual(self.create(27965, **self.FORM), "no")
        self.assertFalse(other.exists())
        # New passwords and a different number of slots.
        self.assertIsNone(self.create(27965, **{**self.FORM, **self.NEW, "slots": 20, "join": "friends"}))
        made = other.read_bytes().decode()
        for cvar, value in (("zmq_rcon_password", "rcon-password"), ("zmq_stats_password", "stats-password"), ("my_cvar", "5"),
                            ("sv_privatePassword", "private-password"), ("sv_maxClients", "20"), ("g_password", "friends")):
            self.assertEqual(control.get(made, cvar), value)
        self.assertEqual(control.rename("New Year Instagib!", 27961, 27965), "New Year CA!")

    def test_settings_from_scratch(self):
        _, target, _ = self.folders()
        form = {**self.FORM, "source": None}
        self.assertEqual(self.create(27964, **form), "Passwords are missing")
        self.assertIsNone(self.create(27964, **form, **self.NEW))
        text = target.read_text(encoding="utf-8")
        self.assertNotIn("CHANGE_ME", text)
        self.assertEqual([control.get(text, cvar) for cvar in ("sv_hostname", "sv_tags", "qlx_owner", "g_password", "sv_maxClients")],
                         ["[Fan] CTF", "ru", "76561198000000001", None, None])

    def test_bad_settings_are_refused(self):
        origin, target, _ = self.folders()
        origin.write_text('set sv_hostname "FFA"\n')
        good = {**self.FORM, **self.NEW}
        for change in (dict(name=""), dict(name=" "), dict(name='a"; quit'), dict(name="a;b"), dict(name="a\\b"), dict(name="a\nset x 1"),
                       dict(name="a" * 65), dict(name=5), dict(name=None), dict(top='"'), dict(tags="\r"), dict(bottom="\u2028"),
                       dict(owner=""), dict(owner="1" * 17), dict(owner="76561198000000001\n"), dict(slots="16"), dict(slots=True),
                       dict(slots=1), dict(slots=65), dict(join=None), dict(join="with space"), dict(join='"'), dict(join="a" * 33),
                       dict(rcon="short"), dict(rcon="a" * 65), dict(stats="quote\"quote"), dict(private="\u043f\u0430\u0440\u043e\u043b\u044c\u043f\u0430\u0440\u043e\u043b\u044c"),
                       dict(private="new\nlines-here"), dict(source=6379), dict(source="27960"), dict(source=[27960]), dict(source="../ffa"),
                       dict(exec="x")):
            self.assertTrue(self.create(27964, **{**good, **change}), change)
        partial = dict(good)
        del partial["stats"]
        self.assertTrue(self.create(27964, **partial))
        self.assertFalse(target.exists())
        self.assertEqual((self.calls, self.commands), ([], []))
        # Passwords stay out of the log and the snapshot.
        self.control.request(f"create 27964 {json.dumps(good)}".encode())
        self.assertNotIn("rcon-password", json.dumps(self.snapshot()))

    def test_unknown_requests_are_ignored(self):
        self.assertEqual(self.ask(b"", b"\xff", b"stop", b"stop redis", b"stop 6379", b"stop 27960 27961", b"stop  27960",
                                  b"stop 27960\n", b"kill 27960", b"STOP 27960", b"start ../27960", b"restart 027960",
                                  b"start 27963 27960", b"start 27963 {}", b"start 27963 ", b"create 27963", b"create 27963 ",
                                  b"create 27963 5", b"create 27963 []", b"create 27963 {", b"create 6379 {}", b"create {}"), [])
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
        self.assertEqual(set(data["settings"].values()), {False})
        (self.project / "servers/ffa").mkdir(parents=True)
        (self.project / "servers/ffa/secret.cfg").touch()
        self.assertEqual([port for port, known in self.snapshot()["settings"].items() if known], ["27960"])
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
        self.assertEqual(control.MODES, monitor.SERVERS)
        # Every published port is behind the country filter, in both places that name the range.
        first, last = min(found), max(found)
        self.assertEqual(sorted(found), list(range(first, last + 1)))
        self.assertIn(f'GEOBLOCK_PORTS="{first}:{last} {first + 1000}:{last + 1000}"',
                      (ROOT / "geoblock/geoblock.conf").read_text(encoding="utf-8"))
        self.assertIn(f"--dport {first}:{last} ", (ROOT / "geoblock/geoblock.sh").read_text(encoding="utf-8"))
        bases = set()
        for name in found.values():
            bases.add(re.search(r'qlx_redisDatabase "(\d+)"', (ROOT / "servers" / name / "server.cfg").read_text(encoding="utf-8"))[1])
            self.assertIn(f"\nservers/{name}/secret.cfg\n", (ROOT / ".gitignore").read_text(encoding="utf-8"))
        self.assertEqual(len(bases), len(found))

    def test_group_of_the_panel(self):
        self.assertEqual(control.monitor_gid(), 1000)
        for text, gid in (("# MONITOR_GID=5\n", 1000), ("A=1\nMONITOR_GID=1001\n", 1001), ('MONITOR_GID="7"', 7)):
            (self.project / ".env").write_text(text)
            self.assertEqual(control.monitor_gid(), gid)


def event(action, second, container="ffa-id", service="ffa", **details):
    return {"Action": action, "timeNano": second * 10**9 + 5,
            "Actor": {"ID": container, "Attributes": {"com.docker.compose.service": service, **details}}}


class CrashTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.folder = self.project / "crashes"
        self.folder.mkdir()
        self.paths, self.failure = [], None
        self.log = "first\nsignal caught: 'Segmentation fault'\n"

        def docker(method, path, body=None, timeout=60, raw=False):
            self.assertEqual((method, raw), ("GET", True))
            self.paths.append(path)
            if self.failure:
                raise self.failure
            # Docker splits the log into pieces, not always at the ends of characters.
            data = self.log.encode()
            return b"".join(b"\1\0\0\0" + len(part).to_bytes(4, "big") + part for part in (data[:7], data[7:]) if part)

        for change in (patch.object(control, "PROJECT", self.project), patch.object(control, "docker", docker),
                       patch.object(control.os, "chown", lambda *args: None, create=True)):
            change.start()
            self.addCleanup(change.stop)
        self.crashes = control.Crashes()

    def saved(self, *events):
        """The names of the files after these events."""
        with self.assertLogs(level="INFO"):
            control.logging.info("start")
            for e in events:
                self.crashes.handle(e)
        return sorted(path.name for path in self.folder.iterdir())

    def test_crash(self):
        self.assertEqual(self.saved(event("die", 1798480782, exitCode="1")), ["20261228T175942Z-ffa.log"])
        self.assertEqual(self.paths, ["/containers/ffa-id/logs?stdout=1&stderr=1&timestamps=1&tail=5000"
                                      "&until=1798480782.000000005"])
        self.assertEqual((self.folder / "20261228T175942Z-ffa.log").read_bytes().decode(),
                         "ffa crashed at 2026-12-28 17:59:42 UTC, exit code 1\n\n" + self.log)
        # After a break the events go on from here.
        self.assertEqual(self.crashes.since, 1798480782 * 10**9 + 6)

    def test_ends_without_a_crash(self):
        self.assertEqual(self.saved(
            event("die", 1000, exitCode="0"),
            event("kill", 2000, signal="9"), event("die", 2001, exitCode="137"),
            event("die", 3000, service="redis", exitCode="1")), [])
        # The kill belonged to the previous end. Without one it is the lack of memory.
        self.assertEqual(len(self.saved(event("die", 4000, exitCode="137"))), 1)

    def test_crashes_in_a_row(self):
        row = [event("die", 1000 + 60 * n, exitCode="1") for n in range(5)]
        self.assertEqual(self.saved(*row), ["19700101T001640Z-ffa.log"])
        # Another server and a later crash are not part of it.
        self.assertEqual(len(self.saved(event("die", 1250, "duel-id", "duel", exitCode="1"),
                                        event("die", 1500, exitCode="1"))), 3)

    def test_no_passwords(self):
        (self.project / "servers/ffa").mkdir(parents=True)
        (self.project / "servers/ffa/secret.cfg").write_text('set zmq_rcon_password "hunter2222"\n')
        self.log = "Имя: hi\nzauth: ALLOWED username=rcon x=abc\nset g_Password abc\nfrom chat: hunter2222!\n"
        name, = self.saved(event("die", 1000, exitCode="1"))
        text = (self.folder / name).read_text(encoding="utf-8")
        self.assertEqual(text.split("\n\n", 1)[1], "Имя: hi\n" + "[a line with a password was here]\n" * 2 + "from chat: ***!\n")

    def test_old_files_go(self):
        (self.folder / "notes.txt").touch()
        for n in range(control.CRASH_FILES):
            (self.folder / f"20250101T0000{n:02d}Z-ffa.log").touch()
        names = self.saved(event("die", 1798480782, exitCode="1"))
        self.assertEqual(len(names), control.CRASH_FILES + 1)
        self.assertNotIn("20250101T000000Z-ffa.log", names)
        self.assertIn("20261228T175942Z-ffa.log", names)
        self.assertIn("notes.txt", names)

    def test_failure_does_not_stop_the_watch(self):
        self.failure = control.DockerError("No such container")
        self.assertEqual(self.saved(event("die", 1000, exitCode="1")), [])
        self.failure = None
        self.folder.rmdir()
        with self.assertLogs(level="ERROR"):
            self.crashes.handle(event("die", 2000, exitCode="1"))

    def test_folder_is_not_in_git(self):
        self.assertIn(f"\n{control.CRASHES}/\n", (ROOT / ".gitignore").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
