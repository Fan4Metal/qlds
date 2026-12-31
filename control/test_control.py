import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import backup
import control
import geoblock
import host
import people
import rules
import shield
import whitelist
import update

ROOT = Path(__file__).resolve().parents[1]
ENOUGH_MEMORY = control.enough_memory
RULES_WORK = geoblock.rules_work
POOL, ITEMS = "/home/steam/ql/baseq3/mappool.txt", "/home/steam/ql/baseq3/workshop.txt"


class ControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.project = Path(tmp.name) / "run", Path(tmp.name) / "project"
        self.root.mkdir()
        self.project.mkdir()
        self.calls, self.commands = [], []
        self.states = {"ffa": "running", "duel": "exited", "redis": "running"}
        # {path in the container: what is mounted there} and more labels of the FFA server, and when they all were started.
        self.mounts, self.labels, self.started = {}, {}, "2001-01-01T00:00:00.123456789Z"
        (self.project / "compose.yml").write_bytes((ROOT / "compose.yml").read_bytes())
        self.image = control.image()
        self.failure = None
        self.result = SimpleNamespace(returncode=0, stderr="")

        def docker(method, path, body=None, timeout=60):
            if self.failure:
                raise control.DockerError(self.failure)
            if method == "GET" and path.endswith("-id/json"):
                return {"State": {"StartedAt": self.started}}
            if method == "GET" and not path.startswith("/containers/json"):
                return {}
            if method == "GET":
                return [{"Id": name + "-id", "State": state, "Image": self.image, "Labels": {"com.docker.compose.service": name, **(self.labels if name == "ffa" else {})},
                         "Mounts": [{"Source": str(source), "Destination": target} for target, source in self.mounts.items()] if name == "ffa" else []}
                        for name, state in self.states.items()]
            self.calls.append((path, body))

        def run(command, **options):
            self.commands.append((command, options["cwd"]))
            self.files = options["env"]["COMPOSE_FILE"]
            return self.result

        for change in (patch.object(control, "PROJECT", self.project), patch.object(control, "docker", docker),
                       patch.object(control, "FILTER", Path(tmp.name)), patch.object(control.time, "sleep", lambda seconds: None),
                       patch.object(control.subprocess, "run", run), patch.object(control, "enough_memory", lambda *args: None),
                       patch.object(control.os, "chown", lambda *args: None, create=True), patch.object(control, "STARTED", {}),
                       patch.object(update, "look", lambda project: dict(available=False)), patch.object(shield, "works", lambda: False)):
            change.start()
            self.addCleanup(change.stop)
        self.control = control.Control(self.root, 1000)

    def ask(self, *requests):
        """Send requests, carry out the accepted ones and return their results."""
        done = len(self.control.log)
        with self.assertLogs(level="INFO"):
            control.logging.info("start")
            for request in requests:
                self.control.request(request)
            while not self.control.queue.empty():
                self.control.carry_out(*self.control.queue.get())
        return [(e["action"], e["port"], e["error"]) for e in list(self.control.log)[done:]]

    def test_shield(self):
        self.assertEqual(self.snapshot()["shield"], dict(on=False, stopped=False, able=False, busy=None, answer=None))
        asked = []
        with patch.object(self.control.shield, "request", asked.append):
            self.control.request(b'shield {"install":true}')
            self.control.request(b"shield 5")
        self.assertEqual(asked, [{"install": True}])
        self.control.shield.busy = dict(time=1)
        self.assertEqual(self.control.occupied(), "the filter")

    def test_password(self):
        path, good = self.project / "monitor-local/password", "New-password:1234'%$"
        path.parent.mkdir()
        def ask(**form):
            self.control.host(dict(form, request="r"))
            return json.loads((self.root / "host.json").read_text(encoding="utf-8"))["error"]
        with self.assertLogs(level="INFO") as logged:
            self.assertIsNone(ask(password=good))
            self.assertEqual(path.read_text(), good + "\n")
            for wrong in ("short", "x" * 129, "with a space 123456", 'with"quote1234567', "with\\slash12345678", "пароль-пароль-пароль", "line\nline\nline\nline", 5, None):
                self.assertIn("16 to 128", ask(password=wrong), wrong)
            self.assertIn("Unknown", ask(password=good, more=1))
        self.assertEqual((path.read_text(), [p.name for p in path.parent.iterdir()]), (good + "\n", ["password"]))
        self.assertEqual([(e["action"], e["error"]) for e in self.control.log], [("password", None)])
        self.assertNotIn(good, "".join(logged.output) + json.dumps(self.snapshot()) + (self.root / "host.json").read_text())
        self.assertIn("host", self.snapshot())

    def test_reboot(self):
        steps, answers = [], []
        def ask(reboot=True):
            self.control.host(dict(reboot=reboot, request="r"))
            return json.loads((self.root / "host.json").read_text(encoding="utf-8"))["error"]
        def go(error=None):
            # The page has its answer and the journal its entry by now, and nothing else may begin.
            answers.append((json.loads((self.root / "host.json").read_text(encoding="utf-8"))["error"], self.snapshot()["host"]["rebooting"], self.control.log[-1]["action"]))
            self.control.request(b"restart 27960")
            self.assertEqual((self.control.busy, self.control.occupied()), ({}, "the reboot of the host"))
            steps.append("reboot")
            if error:
                raise control.host.HostError(error)
        with patch.object(control.host, "reboot", go), patch.object(control.time, "sleep", steps.append), self.assertLogs(level="INFO"):
            self.assertIsNone(ask())
            self.assertEqual((steps, answers), ([control.host.NOTICE, "reboot"], [(None, True, "reboot")]))
            self.assertIn("Unknown", ask("now"))
            self.control.busy[27960] = "restart", 1
            self.assertIn("busy: restart 27960", ask())
            self.assertIn("restart 27960", self.snapshot()["host"]["busy"])
            self.control.busy.clear()
            self.control.upkeep.busy = dict(action="backup", step=None, time=1)
            self.assertIn("the backup", ask())
            self.control.upkeep.busy = None
            self.assertEqual(len(steps), 2)
        self.assertEqual([bool(entry["error"]) for entry in self.control.log], [False, True, True])
        with patch.object(control.host, "reboot", lambda: go("Access denied")), patch.object(control.time, "sleep", steps.append), self.assertLogs(level="INFO"):
            self.assertIsNone(ask())
        self.assertEqual((self.control.log[-1]["action"], self.control.log[-1]["error"], self.snapshot()["host"]["rebooting"]), ("reboot", "Access denied", False))
        stat = self.root / "stat"
        self.assertIsNone(control.host.state(stat)["since"])
        stat.write_text("cpu  1 2 3\nbtime 1798700000\nprocesses 5\n")
        with patch.object(control.host, "REQUIRED", self.root / "reboot-required"):
            self.assertEqual(control.host.state(stat), dict(since=1798700000, required=False))
            control.host.REQUIRED.write_text("*** System restart required ***")
            self.assertTrue(control.host.state(stat)["required"])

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

    FORM = dict(mode="ctf", title="Night CTF", source=27960, name="[Fan] CTF", top="^7Fan \u2605", bottom="^7Moscow", tags="ru", owner="76561198000000001",
                slots=16, join="")
    NEW = dict(rcon="rcon-password", stats="stats-password", private="private-password")

    def create(self, **form):
        """Send the form, carry out the start and return the port and the error."""
        self.control.log.clear()    # It keeps a limited number of entries.
        results = self.ask(f"create {json.dumps(dict(form, request='abc'))}".encode())
        answer = self.snapshot()["created"]
        self.assertEqual(answer.pop("request"), "abc")
        port, error = answer["port"], answer["error"]
        self.assertEqual(results, [] if error else [("create", port, None), ("start", port, None)])
        return port, error

    def folders(self):
        for name in control.MODES:
            folder = self.project / "servers" / name
            folder.mkdir(parents=True)
            for path in (ROOT / "servers" / name).iterdir():
                if path.name != "secret.cfg":
                    (folder / path.name).write_bytes(path.read_bytes())
            (folder / "autoexec.cfg").write_text('// set sv_maxClients "8"\nset sv_maxClients "16"\n')
        for name in ("access.txt", "workshop.txt"):
            (self.project / name).touch()
        (self.project / "instances").mkdir()
        return self.project / "servers/ffa/secret.cfg"

    def test_log(self):
        answer = lambda: json.loads((self.root / "log.json").read_text(encoding="utf-8"))
        with patch.object(control, "log_for_panel", lambda form: (f"text of {form['port']}", 3)):
            self.control.read_log({"port": 27960, "request": "a"}) if self.control.reading.acquire() else None
        self.assertEqual({key: value for key, value in answer().items() if key != "time"}, dict(request="a", text="text of 27960", denied=3, error=None))
        with self.assertLogs(level="ERROR"):
            self.control.reading.acquire()
            self.control.read_log({"port": 1, "request": "b"})
        self.assertEqual((answer()["request"], answer()["error"]), ("b", "Unknown server"))
        self.assertFalse(self.control.reading.locked())
        self.control.crashed(27960, 1000)
        self.assertEqual([(entry["action"], entry["port"], entry["time"]) for entry in self.control.log], [("crash", 27960, 1000)])

    def test_settings_from_another_server(self):
        origin = self.folders()
        self.assertIn("servers/ffa/secret.cfg is missing", self.create(**self.FORM)[1])
        text = ('// Names\r\nset zmq_rcon_password "ffa"\nset sv_hostname "[Fan] RU Classic FFA 3"\n'
                'set qlx_serverBrandTopField "^7Fan\'s Server \u2605"\nset sv_tags "ru,ffa,stats"\n'
                'set qlx_owner "76561198000000001"\nset g_password "closed"\nset my_cvar 5\n// set sv_hostname "FFA"')
        origin.write_bytes(text.encode())
        offer = self.snapshot()["new"]
        self.assertEqual(offer["sources"], {"27960": dict(name="[Fan] RU Classic {mode} 3", top="^7Fan's Server \u2605 {mode}",
                                                          bottom="", tags="ru,stats", owner="76561198000000001")})
        self.assertEqual(offer["modes"][4], dict(id="ctf", title="CTF", slots=16))
        self.assertNotIn("closed", json.dumps(offer))
        # Duel has a container. The other servers of compose.yml were never set up and leave their ports.
        self.assertEqual(self.create(**self.FORM), (27961, None))
        target = self.project / "instances/ctf-27961/secret.cfg"
        # Passwords of the other server, the way in is what the form says.
        self.assertEqual(target.read_bytes().decode(), text.replace("[Fan] RU Classic FFA 3", "[Fan] CTF")
                         .replace("Fan's Server", "Fan").replace("ru,ffa,stats", "ru").replace("closed", "")
                         + '\nset qlx_serverBrandBottomField "^7Moscow"\nset qlx_redisDatabase "6"\n')
        self.assertEqual(target.stat().st_mode, origin.stat().st_mode)
        self.assertEqual(origin.read_bytes(), text.encode())
        (command, _), = self.commands
        self.assertEqual((command[-1], self.files), ("ctf-27961", "compose.yml:instances/compose.json"))
        # The name in the panel is taken now.
        self.assertIn("already", self.create(**{**self.FORM, "title": "night ctf"})[1])
        # A failed attempt leaves nothing behind.
        def refuse(path, *args, opened=os.open):
            if Path(path).name == "secret.cfg":
                raise PermissionError("no")
            return opened(path, *args)
        with patch.object(control.os, "open", refuse):
            self.assertEqual(self.create(**{**self.FORM, "title": "CTF 2"}), (None, "no"))
        self.assertEqual([path.name for path in (self.project / "instances").glob("*-*")], ["ctf-27961"])
        # New passwords and a different number of slots, the settings of a server made in the panel.
        self.assertEqual(self.create(**{**self.FORM, **self.NEW, "source": 27961, "mode": "ca", "title": "CA", "slots": 20, "join": "friends"}),
                         (27963, None))
        made = (self.project / "instances/ca-27963/secret.cfg").read_bytes().decode()
        for cvar, value in (("zmq_rcon_password", "rcon-password"), ("zmq_stats_password", "stats-password"), ("my_cvar", "5"),
                            ("sv_privatePassword", "private-password"), ("sv_maxClients", "20"), ("g_password", "friends"),
                            ("qlx_redisDatabase", "7")):
            self.assertEqual(control.get(made, cvar), value)
        self.assertEqual(control.unnamed("New Year Instagib!", "instagib_ffa_pql"), "New Year {mode}!")
        self.assertEqual([(s["port"], s["title"], s["deletable"]) for s in self.snapshot()["servers"]],
                         [(27960, "FFA", False), (27961, "Night CTF", True), (27962, "Duel", False), (27963, "CA", True)])

    def test_settings_from_scratch(self):
        self.folders()
        form = {**self.FORM, "source": None}
        self.assertEqual(self.create(**form), (None, "Passwords are missing"))
        self.assertEqual(self.create(**form, **self.NEW), (27961, None))
        text = (self.project / "instances/ctf-27961/secret.cfg").read_text(encoding="utf-8")
        self.assertNotIn("CHANGE_ME", text)
        self.assertEqual([control.get(text, cvar) for cvar in ("sv_hostname", "sv_tags", "qlx_owner", "g_password", "sv_maxClients")],
                         ["[Fan] CTF", "ru", "76561198000000001", None, None])

    def test_services_are_like_those_of_the_project(self):
        """A server made in the panel differs from the one in compose.yml only where it has to."""
        self.folders()
        form = {**self.FORM, **self.NEW, "source": None}
        self.create(**{**form, "mode": "instagib_ffa_pql", "title": "Insta"})
        (service, made), = json.loads((self.project / "instances/compose.json").read_text())["services"].items()
        port = int(service.rpartition("-")[2])
        block = re.search(r"\n  instagib_ffa_pql:\n(.*?)\n\n", (ROOT / "compose.yml").read_text(encoding="utf-8"), re.S)[1]
        block = re.sub(r"\s#.*", "", block)
        listed = lambda key: re.findall(r"^      - (\S+)\s*$", re.search(rf"^    {key}:\n((?:      .*\n|\s*\n)*)", block + "\n", re.M)[1], re.M)
        renamed = lambda values: sorted(value.replace("2796%d" % (port - 27960), "27961").replace("2896%d" % (port - 27960), "28961")
                                        .replace(f"instances/{service}", "servers/instagib_ffa_pql") for value in values)
        self.assertEqual(renamed(made["volumes"]), sorted(listed("volumes")))
        self.assertEqual(renamed(made["environment"]), sorted(listed("environment")))
        self.assertEqual(renamed(made["ports"][:2]), sorted(listed("ports"))[:2])
        self.assertEqual(made["ports"][2], f"${{RCON_BIND:-127.0.0.1}}:{port + 1000}:{port + 1000}")
        self.assertIn(f"&ql-image {made['image']}\n", (ROOT / "compose.yml").read_text(encoding="utf-8"))
        # Maps of its own instead of those of the mode.
        (self.project / "instances" / service / "mappool.txt").touch()
        control.write_compose()
        self.assertIn(f"./instances/{service}/mappool.txt:/home/steam/ql/baseq3/mappool.txt:ro",
                      json.loads((self.project / "instances/compose.json").read_text())["services"][service]["volumes"])

    def test_deleting(self):
        self.folders()
        form = {**self.FORM, **self.NEW, "source": None}
        self.assertEqual(self.create(**form)[0], 27961)
        self.assertEqual(self.ask(b"delete 27960"), [("delete", 27960, "Only a server made in the panel can be deleted")])
        self.states["ctf-27961"] = "running"
        self.assertEqual(self.ask(b"delete 27961"), [("delete", 27961, "Stop the server first")])
        self.assertTrue((self.project / "instances/ctf-27961/secret.cfg").is_file())
        self.states["ctf-27961"] = "exited"
        self.assertEqual(self.ask(b"delete 27961"), [("delete", 27961, None)])
        self.assertEqual(self.calls, [("/containers/ctf-27961-id", None)])
        del self.states["ctf-27961"]
        kept, = (self.project / "instances/deleted").iterdir()
        self.assertEqual(sorted(path.name for path in kept.iterdir()), ["instance.json", "secret.cfg"])
        self.assertEqual(json.loads((self.project / "instances/compose.json").read_text()), {"services": {}})
        self.assertNotIn("27961", self.snapshot()["states"])
        # The port and the database wait until there are no others.
        del self.commands[:]
        for number in range(9):
            port, error = self.create(**{**form, "title": f"CTF {number}"})
            self.assertEqual((port == 27961, error), (False, None))
        self.assertFalse([command for command, _ in self.commands if "redis-cli" in command])
        port, error = self.create(**{**form, "title": "CTF 9"})
        self.assertEqual((port == 27961, error), (False, None))
        self.assertEqual([command[-3:] for command, _ in self.commands if "redis-cli" in command], [["-n", "6", "FLUSHDB"]])
        self.assertIn("No room", self.create(**{**form, "title": "CTF 10"})[1])
        self.assertEqual(control.vacant([1, 2, 3], [2], [1, 3, 1]), 3)
        self.assertEqual(control.vacant([1, 2, 3], [], [1, 3]), 2)

    def test_first_server_of_an_installed_project(self):
        self.folders()
        example = self.project / "servers/ctf/secret.cfg.example"
        self.assertEqual(self.snapshot()["new"]["owner"], "")
        (self.project / "access.txt").write_text("# 76561198000000009|admin\n76561198000000002|ban\n 76561198000000003 | admin\n00000000000000000|admin\n")
        self.assertEqual(self.snapshot()["new"]["owner"], "76561198000000003")
        # The game reads its passwords as an ordinary user, nobody else has to.
        stat, given = Path.stat, []
        def owned(path, **options):
            result = stat(path, **options)
            return SimpleNamespace(st_uid=uid, st_gid=uid, st_mode=0o100644) if path == example else result
        for uid, wanted in ((0, (1000, 1000)), (1001, (1001, 1001))):
            with patch.object(Path, "stat", owned), patch.object(control.os, "chown", lambda path, *owner: given.append((Path(path).name, owner)), create=True):
                self.assertIsNone(self.create(**{**self.FORM, **self.NEW, "source": None, "title": f"CTF {uid}"})[1])
            self.assertIn(("secret.cfg", wanted), given)
            del given[:]

    def test_paused_command(self):
        with patch.object(control.subprocess, "run", lambda command, **options: SimpleNamespace(returncode=len(command))):
            self.assertEqual(control.paused(["docker", "pull", "x"]), 3)

    def change(self, port=27960, **form):
        """Send changed settings and return the error."""
        self.control.log.clear()    # It keeps a limited number of entries.
        results = self.ask(f"settings {port} {json.dumps(dict(form, request='abc'))}".encode())
        answer = self.snapshot()["saved"]
        self.assertEqual((answer["request"], answer["port"]), ("abc", port))
        self.assertEqual(results, [] if answer["error"] else [("settings", port, None)])
        return answer["error"]

    def form(self, port=27960, **changes):
        """What the panel sends if nobody touches the form."""
        values = self.snapshot()["current"][str(port)]
        return {**{key: values[key] for key in ("name", "top", "bottom", "tags", "owner", "slots", "playing")}, **changes}

    def test_changed_settings(self):
        path = self.folders()
        text = ('// Names\r\nset zmq_rcon_password "rcon-secret"\r\nset sv_hostname "Old; name"\r\nset qlx_owner "76561198000000001"\r\n'
                'set g_password "closed"\r\nset my_cvar 5\r\n')
        path.write_bytes(text.encode())
        data = self.snapshot()
        self.assertEqual(data["current"]["27960"], dict(
            name="Old name", top="", bottom="", tags="", title="FFA", mode="ffa", owner="76561198000000001", slots=16, playing=0,
            locked=True, start="", own_maps=False, items=[], **{key: control.current(control.servers()[27960])[key] for key in ("maps", "rules", "plugins")}))
        self.assertIn("campgrounds", data["current"]["27960"]["maps"])
        self.assertNotIn("closed", json.dumps(data))
        self.assertEqual(data["changed"], [27960])
        # Started after the last change.
        self.started = "2100-01-01T00:00:00Z"
        control.STARTED.clear()
        self.assertEqual(self.snapshot()["changed"], [])
        # Nothing touched, nothing written: the name has a sign that the panel does not show.
        self.assertIsNone(self.change(**self.form()))
        self.assertEqual((path.read_bytes(), path.with_name("secret.cfg.previous").exists()), (text.encode(), False))
        self.assertIsNone(self.change(**self.form(name=" New \u2605 ", slots=20, playing=12, tags="ru")))
        self.assertEqual(path.read_bytes().decode(), text.replace("Old; name", "New \u2605") +
                         'set sv_tags "ru"\nset sv_maxClients "20"\nset teamsize "12"\n')
        self.assertEqual(path.with_name("secret.cfg.previous").read_bytes(), text.encode())
        self.assertIsNone(self.change(**self.form(join="", rcon="another-secret")))
        self.assertEqual([control.get(path.read_text(encoding="utf-8"), cvar) for cvar in ("g_password", "zmq_rcon_password", "sv_hostname")],
                         ["", "another-secret", "New \u2605"])
        self.assertFalse(self.snapshot()["current"]["27960"]["locked"])
        self.assertIsNone(self.change(**self.form(join="friends")))
        self.assertEqual(control.get(path.read_text(encoding="utf-8"), "g_password"), "friends")
        # Not a word of it reaches Docker, and no files of the work are left.
        self.assertEqual((self.calls, self.commands), ([], []))
        self.assertEqual([p.name for p in path.parent.glob("*.tmp")], [])

        written = path.read_bytes()
        for change in (dict(name=""), dict(name='a"; quit'), dict(owner="1"), dict(slots=1), dict(slots="16"), dict(playing=65), dict(playing=None),
                       dict(playing=True), dict(join=None), dict(join="with space"), dict(rcon="short"), dict(private=None), dict(exec="x"),
                       dict(title="Other"), dict(maps=[]), dict(maps="campgrounds"), dict(maps=["../x"]), dict(maps=["nosuchmap"]), dict(maps=[5]),
                       dict(maps=[["a"]]), dict(maps=["a"] * 301), dict(start="nosuchmap"), dict(start=None), dict(start='campgrounds ffa"')):
            self.assertTrue(self.change(**self.form(**change)), change)
        self.assertTrue(self.change(**{}))
        self.assertIn("missing", self.change(27963, **self.form()))
        self.assertEqual(path.read_bytes(), written)
        self.assertEqual(self.ask(b"settings", b"settings 27960", b"settings 27960 []", b"settings 6379 {}", b"settings 27960 {"), [])

    def test_rules(self):
        path = self.folders()
        for mode in ("ffa", "duel"):
            with (self.project / f"servers/{mode}/autoexec.cfg").open("a") as file:
                file.write('set sv_warmupReadyPercentage "0.33"\nset g_voteFlags "30568"\n')
        (self.project / "servers/duel/secret.cfg").touch()
        (self.project / "minqlx-plugins").mkdir()
        for plugin in (ROOT / "minqlx-plugins").glob("*.py"):
            (self.project / "minqlx-plugins" / plugin.name).touch()
        text = 'set sv_hostname "FFA"\nset qlx_owner "76561198000000001"\nset g_warmupDelay "20" // longer\n'
        path.write_text(text, newline="")
        before = self.snapshot()["current"]["27960"]
        self.assertEqual({key: before["rules"][key] for key in ("warmup", "ready", "weapon", "votes")},
                         dict(warmup=[20, 15], ready=[None, 33], weapon=[None, 5], votes=[None, 30568]))
        self.assertNotIn("weapon", self.snapshot()["current"]["27962"]["rules"])
        self.assertIsNone(before["plugins"]["own"])
        self.assertEqual(before["plugins"]["default"], before["plugins"]["all"])
        # As in the mode: no line of its own.
        self.assertIsNone(self.change(**self.form(rules=dict(warmup=None, ready=50, weapon=5, vote=0))))
        self.assertEqual(path.read_text(), 'set sv_hostname "FFA"\nset qlx_owner "76561198000000001"\nset sv_warmupReadyPercentage "0.5"\nset g_allowVote "0"\n')
        self.assertEqual(self.snapshot()["current"]["27960"]["rules"]["ready"], [50, 33])
        few = ["ban", "essentials", "monitoring", "permission", "plugin_manager"]
        self.assertIsNone(self.change(**self.form(plugins=few[::-1])))
        self.assertEqual(control.get(path.read_text(), "qlx_plugins"), ", ".join(few))
        self.assertEqual(self.snapshot()["current"]["27960"]["plugins"]["own"], few)
        written = path.read_bytes()
        for wrong in (dict(rules=[]), dict(rules=dict(fraglimit=5)), dict(rules=dict(timelimit=5)), dict(rules=dict(ready=0)), dict(rules=dict(ready="50")),
                      dict(rules=dict(vote=True)), dict(plugins="ban"), dict(plugins=few[1:4]), dict(plugins=[*few, "nosuch"]), dict(plugins=[*few, 'a"; quit'])):
            self.assertTrue(self.change(**self.form(**wrong)), wrong)
        self.assertEqual(path.read_bytes(), written)
        # The game takes the list from the environment only, so the container has to be a new one.
        made = lambda: json.loads((self.project / "instances/compose.json").read_text())["services"]
        self.assertEqual(made()["ffa"], dict(environment=["QLX_PLUGINS=" + ",".join(few)], labels={"qlds.plugins": ",".join(few)}))
        container, server = control.containers()[27960], control.servers()[27960]
        self.assertTrue(control.outdated(container, server))
        self.labels = {"qlds.plugins": ",".join(few)}
        self.assertFalse(control.outdated(control.containers()[27960], server))
        self.assertIsNone(self.change(**self.form(plugins=None)))
        self.assertTrue(control.outdated(control.containers()[27960], server))
        self.assertNotIn("ffa", made())
        self.assertIsNone(control.get(path.read_text(), "qlx_plugins"))
        # Another mode takes none of it.
        path.write_text(text + 'set serverstartup "map asylum ffa"\nset teamsize "18"\nset g_weaponrespawn "2"\n', newline="")
        self.create(**self.FORM)
        made = (self.project / "instances/ctf-27961/secret.cfg").read_text(encoding="utf-8")
        self.assertEqual([control.get(made, cvar) for cvar in ("g_warmupDelay", "serverstartup", "teamsize", "g_weaponrespawn")], [None] * 4)

    def test_rules_match_the_project(self):
        script = (ROOT / "monitor/rules.js").read_text(encoding="utf-8")
        services = re.split(r"^  (\w+):$", (ROOT / "compose.yml").read_text(encoding="utf-8"), flags=re.M)
        for mode in control.MODES:
            passed = re.search("- QLX_PLUGINS=(.*)", services[services.index(mode) + 1])
            listed = rules.listed((ROOT / "servers" / mode / "autoexec.cfg").read_text(encoding="utf-8"), control.get)
            self.assertEqual(passed and passed[1].split(","), listed, mode)
            config = (ROOT / "servers" / mode / "autoexec.cfg").read_text(encoding="utf-8")
            factories = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "servers" / mode).glob("*.factories"))
            told = rules.current(mode, None, config, ROOT / "minqlx-plugins", control.get)
            for key, rule in rules.of_mode(mode).items():
                # The factory would be stronger.
                self.assertNotIn(f'"{rule.cvar}"'.lower(), factories.lower())
                self.assertIn(f'["{key}", tr' if key != "votes" else "g_voteFlags", script)
            self.assertEqual((told["rules"]["ready"], told["rules"]["vote"]), ([None, 33], [None, 1]))
            self.assertTrue(set(rules.NEEDED) <= set(told["plugins"]["default"]) <= set(told["plugins"]["all"]), mode)
        self.assertEqual(sorted(re.findall(r"^  (\w+):tr\(", script, re.M)), rules.available(ROOT / "minqlx-plugins"))
        self.assertIn(f"const NEEDED = {json.dumps(list(rules.NEEDED))};", script)

    def test_changed_name_in_the_panel(self):
        self.folders()
        self.create(**{**self.FORM, **self.NEW, "source": None})
        self.assertIsNone(self.change(27961, **self.form(27961, title=" Day CTF ")))
        self.assertEqual(self.snapshot()["servers"][1]["title"], "Day CTF")
        self.assertIn("already", self.change(27961, **self.form(27961, title="duel")))

    def test_own_maps(self):
        path = self.folders()
        path.write_text('set sv_hostname "FFA"\nset qlx_owner "76561198000000001"\n')
        mode, own = self.project / "servers/ffa/mappool.txt", self.project / "instances/ffa/mappool.txt"
        (self.project / "servers/ffa/autoexec.cfg").write_text('set serverstartup "map bloodrun ffa"\nset qlx_defaultMapToChangeTo "bloodrun"\n')
        mode.write_text("# A comment: x|ffa\nbloodrun|ffa\nAsylum|ffa\ntrinity|other\n#theedge|ffa\n")
        self.mounts[POOL] = mode
        # The first map of autoexec.cfg has no effect, the command line of the image is stronger.
        data = self.snapshot()
        self.assertEqual((data["current"]["27960"]["maps"], data["current"]["27960"]["start"], data["maps"]["ffa"]),
                         (["bloodrun", "asylum", "trinity"], "", dict(asylum=True, bloodrun=True, theedge=False, trinity=True)))
        self.assertIsNone(self.change(**self.form(maps=["trinity", "bloodrun", "asylum"], start="")))
        self.assertFalse(own.exists())
        self.assertEqual(self.ask(b"restart 27960"), [("restart", 27960, None)])
        self.assertEqual((self.calls.pop(), self.commands), (("/containers/ffa-id/restart", None), []))
        # A map of another mode, one that was switched off, and one with a factory of its own.
        self.assertIsNone(self.change(**self.form(maps=["theedge", "trinity", "aerowalk"], start="theedge")))
        self.assertEqual(own.read_text(), "aerowalk|ffa\ntheedge|ffa\ntrinity|other\n")
        self.assertEqual([control.get(path.read_text(), cvar) for cvar in ("serverstartup", "qlx_defaultMapToChangeTo")], ["map theedge ffa", "theedge"])
        data = self.snapshot()
        self.assertEqual((data["current"]["27960"]["own_maps"], data["changed"]), (True, [27960]))
        services = json.loads((self.project / "instances/compose.json").read_text())["services"]
        self.assertEqual(services, {"ffa": {"volumes": ["./instances/ffa/mappool.txt:/home/steam/ql/baseq3/mappool.txt:ro"],
                                            "environment": ["SERVERSTARTUP=map theedge ffa"], "labels": {"qlds.start": "map theedge ffa"}}})
        # The container has the other file mounted, so a new one is needed. Once.
        self.assertEqual(self.ask(b"restart 27960"), [("restart", 27960, None)])
        (command, _), = self.commands
        self.assertEqual((self.calls, command[-5:]), ([], ["up", "-d", "--no-deps", "--force-recreate", "ffa"]))
        self.mounts[POOL] = own
        self.labels["qlds.start"] = "map theedge ffa"
        self.ask(b"restart 27960")
        self.assertEqual((self.calls.pop(), len(self.commands)), (("/containers/ffa-id/restart", None), 1))
        # Back to the maps of the mode. The mounted file stays and follows them.
        self.assertIsNone(self.change(**self.form(maps=None, start="")))
        self.assertEqual(own.read_text(), control.FOLLOWS + mode.read_text())
        self.assertEqual([control.get(path.read_text(), cvar) for cvar in ("serverstartup", "qlx_defaultMapToChangeTo")], ["startRandomMap", "bloodrun"])
        self.assertEqual(json.loads((self.project / "instances/compose.json").read_text())["services"]["ffa"].keys(), {"volumes"})
        # The container still has the first map of before.
        self.ask(b"restart 27960")
        self.assertEqual((self.calls, len(self.commands)), ([], 2))
        del self.labels["qlds.start"]
        self.assertEqual((control.pool_file(control.servers()[27960]), self.snapshot()["current"]["27960"]["own_maps"]), (own, False))
        mode.write_text("asylum|ffa\n")
        self.ask(b"restart 27960")
        self.assertEqual((self.snapshot()["current"]["27960"]["maps"], len(self.commands)), (["asylum"], 2))

    def test_new_image(self):
        path = self.folders()
        path.write_text('set sv_hostname "FFA"\n')
        self.started = "2100-01-01T00:00:00Z"
        self.assertEqual(self.snapshot()["changed"], [])
        self.ask(b"restart 27960")
        self.assertEqual((len(self.calls), self.commands), (1, []))
        self.image = "ghcr.io/fan4metal/qlds:0.9.0"
        self.assertEqual(self.snapshot()["changed"], [27960])
        self.ask(b"restart 27960")
        self.assertEqual((len(self.calls), self.commands[0][0][-1]), (1, "ffa"))

    def test_pause_of_the_filter(self):
        self.folders()
        paused = []
        def pause():
            paused.append(1)
            return control.nullcontext()
        server = control.servers()[27960]
        with patch.object(control, "filter_paused", pause):
            for recreate, there, wanted in ((False, True, 1), (True, True, 0), (True, False, 1)):
                del paused[:]
                (self.project / "servers/ffa/secret.cfg").touch()
                with patch.object(control, "has_image", lambda: there):
                    control.compose_up(server, recreate)
                self.assertEqual(len(paused), wanted)

    def test_first_map(self):
        path = self.folders()
        self.create(**{**self.FORM, **self.NEW, "source": None})
        self.assertIsNone(self.change(27961, **self.form(27961, start="campgrounds")))
        service, = json.loads((self.project / "instances/compose.json").read_text())["services"].values()
        self.assertEqual(service["environment"], ["MONITORING=${MONITORING:-0}", "NET_PORT=27961", "SERVERSTARTUP=map campgrounds ctf"])
        for value, wanted in (("map Asylum ffa", "map asylum ffa"), ("map asylum", None), ("map $HOME ffa", None), ("startRandomMap", None), ("", None)):
            path.write_text(f'set serverstartup "{value}"\n')
            self.assertEqual(control.first_map(control.servers()[27960]), wanted)

    def item(self, name, port=27960, action="add"):
        """Add or remove a Workshop item and return the error."""
        with self.assertLogs(level="INFO"):
            self.control.request(f"workshop {port} {json.dumps({action: name, 'request': 'abc'})}".encode())
            for thread in threading.enumerate():
                if thread is not threading.current_thread():
                    thread.join(5)
        answer = self.snapshot()
        self.assertIsNone(answer["loading"])
        self.assertEqual((answer["loaded"]["request"], answer["loaded"]["port"]), ("abc", port))
        self.assertEqual((self.control.log[-1]["action"], self.control.log[-1]["error"]), ("workshop", answer["loaded"]["error"]))
        return answer["loaded"]["error"]

    def test_workshop(self):
        path = self.folders()
        path.write_text('set sv_hostname "FFA"\nset qlx_owner "76561198000000001"\n')
        (self.project / "servers/ffa/mappool.txt").write_text("bloodrun|ffa\n")
        (self.project / "workshop.txt").write_text("# karist\n623436886\n")
        volume, own = self.root / "steamapps", self.project / "instances/ffa/workshop.txt"
        def put(item, *names):
            folder = volume / "workshop/content/282440" / item
            folder.mkdir(parents=True)
            with zipfile.ZipFile(folder / "map.pk3", "w") as archive:
                for name in names:
                    archive.writestr(name, "")
        self.mounts.update({POOL: self.project / "servers/ffa/mappool.txt", ITEMS: self.project / "workshop.txt", control.STEAMAPPS: volume})
        put("623436886", "maps/karist.bsp", "maps/extra.bsp")
        self.assertEqual(self.snapshot()["maps"]["workshop"], dict(karist=False, extra=False))
        # What Steam says and what steamcmd brings.
        steam = {"1631154768": dict(result=1, consumer_app_id=282440, title="Dark \nGrounds", file_size="4264050"),
                 "1111111111": dict(result=1, consumer_app_id=440, title="Hat", file_size=1), "2222222222": dict(result=9),
                 "3333333333": dict(result=1, consumer_app_id=282440, title="Huge", file_size=control.ITEM_SIZE + 1),
                 "4444444444": dict(result=1, consumer_app_id=282440, title="Sounds", file_size=1),
                 "5555555555": dict(result=1, consumer_app_id=282440, title="Never comes", file_size=1),
                 "7777777777": dict(result=1, consumer_app_id=282440, title="Best maps", file_size="1205")}
        def ask(url, data, timeout):
            item = data.decode()[-10:]
            if "Collection" in url:
                answer = dict(collectiondetails=[dict(result=1, children=[{}]) if item == "7777777777" else dict(result=9)])
            else:
                answer = dict(publishedfiledetails=[steam[item]])
            return io.BytesIO(json.dumps(dict(response=answer)).encode())
        pauses, ends = [], [1800, 0]
        filtered = dict(time=time.time(), config=True, paused_until=None)
        (self.root.parent / "eth0.json").write_text(json.dumps(filtered))
        def ask_filter(path, seconds):
            pauses.append((path.name, seconds))
            path.write_text(json.dumps(dict(filtered, time=time.time(), paused_until=time.time() + seconds if seconds else None)))
        brought = {"1631154768": ["maps/DarkGrounds.bsp", "maps/darkgrounds.aas", "maps/deep/x.bsp"], "4444444444": ["sound/a.ogg"]}
        run = control.subprocess.run
        def download(command, **options):
            self.assertEqual([seconds for _, seconds in pauses], [1800])
            if "run" in command and command[-1] in brought:
                put(command[-1], *brought.pop(command[-1]))
            return run(command, **options)
        with patch.object(control, "urlopen", ask), patch.object(control, "ask_filter", ask_filter), patch.object(control.subprocess, "run", download):
            self.assertIsNone(self.item("1631154768"))
            (command, _), = self.commands
            self.assertEqual(command[4:], ["run", "--rm", "--no-deps", "-T", "workshop", "623436886", "1631154768"])
            self.assertEqual([seconds for _, seconds in pauses], ends)
            data = self.snapshot()
            self.assertEqual(data["current"]["27960"]["items"], [dict(id="1631154768", title="Dark Grounds", maps=["darkgrounds"])])
            self.assertEqual((control.workshop_ids(own), data["changed"]), (["623436886", "1631154768"], [27960]))
            services = json.loads((self.project / "instances/compose.json").read_text())["services"]
            self.assertEqual(services, dict(ffa=dict(volumes=[f"./instances/ffa/workshop.txt:{ITEMS}:ro"]),
                                            workshop=dict(volumes=["./instances/workshop.txt:/workshop.txt:ro"])))
            self.assertEqual(control.workshop_ids(self.project / "instances/workshop.txt"), ["623436886", "1631154768"])
            # Its maps are known now. Those in the list keep the item.
            self.assertIsNone(self.change(**self.form(maps=["bloodrun", "darkgrounds", "extra"], start="darkgrounds")))
            self.assertIn("without these maps: darkgrounds", self.item("1631154768", action="remove"))
            self.assertIn("already", self.item("1631154768"))
            self.assertIn("already", self.item("623436886"))
            with patch.object(control, "enough_memory", side_effect=control.DockerError("Not enough memory")):
                del pauses[:]
                self.assertEqual((self.item("5555555555"), pauses), ("Not enough memory", []))
            for name, reason in (("1111111111", "no such item"), ("2222222222", "no such item"), ("3333333333", "too large"), ("4444444444", "no maps"), ("7777777777", "a collection"),
                                 ("5555555555", "no files"), ("../5", "Wrong ID"), (5, "Wrong ID"), (None, "Wrong ID"), ("0123456789", "Wrong ID")):
                del pauses[:]
                self.assertIn(reason, self.item(name), name)
                self.assertIn([seconds for _, seconds in pauses], ([], ends))
            self.result = SimpleNamespace(returncode=1, stderr="no connection\n")
            del pauses[:]
            self.assertEqual(self.item("5555555555"), "no connection")
        with patch.object(control, "urlopen", side_effect=OSError("secret details")):
            self.assertEqual(self.item("6666666666"), "Steam does not answer: OSError")
        # A new item of the project reaches the server too. Without items of its own the file stays mounted.
        (self.project / "workshop.txt").write_text("623436886\n814822182\n")
        self.assertIsNone(self.change(**self.form(maps=["bloodrun"], start="bloodrun")))
        self.assertEqual(control.workshop_ids(own), ["623436886", "814822182", "1631154768"])
        self.assertIsNone(self.item("1631154768", action="remove"))
        self.assertEqual((control.workshop_ids(own), control.workshop_file(control.servers()[27960])), (["623436886", "814822182"], own))
        self.assertIn("does not have", self.item("1631154768", action="remove"))
        self.assertEqual(self.ask(b"workshop 27960", b"workshop 27960 []", b"workshop 6379 {}", b'workshop 27960 {"add":"1631154768"}'), [])

    def test_one_download_at_a_time(self):
        self.control.loading = dict(port=27961, id="5", time=0)
        self.control.request(b'workshop 27960 {"request":"abc","add":"1631154768"}')
        self.assertIn("not over", self.snapshot()["loaded"]["error"])
        self.assertEqual(self.snapshot()["loading"]["port"], 27961)

    def test_pause_of_somebody_else(self):
        path, asked = self.root.parent / "eth0.json", []
        def state(**changes):
            path.write_text(json.dumps(dict(time=time.time(), config=True, paused_until=None, **{}) | changes))
        with patch.object(control, "ask_filter", lambda path, seconds: asked.append(seconds)):
            for before in (dict(paused_until=time.time() + 60), dict(config=False), dict(time=time.time() - 60)):
                state(**before)
                with control.filter_paused():
                    pass
                self.assertEqual(asked, [], before)
            # Made longer by hand in between.
            state()
            with self.assertLogs(level="INFO"), control.filter_paused():
                state(paused_until=time.time() + 3600)
            self.assertEqual(asked, [control.PAUSE])

    def test_foreign_folders_are_not_servers(self):
        self.folders()
        good = dict(port=27966, mode="ffa", title="A", database=6)
        for name, data in (("ffa-27966", {**good, "port": 6379}), ("ffa-27967", good), ("ffa-27968", {**good, "mode": "../ffa"}),
                           ("ffa-27969", {**good, "mode": []}), ("ffa-27970", []), ("ffa-27971", {**good, "port": "27971"})):
            (self.project / "instances" / name).mkdir()
            (self.project / "instances" / name / "instance.json").write_text(json.dumps(data))
        self.assertEqual(control.instances(), {})

    def test_memory(self):
        folder = self.root / "meminfo"
        with patch.object(control, "Path", lambda path: folder):
            for megabytes, enough in ((control.MEMORY, True), (control.MEMORY - 1, False)):
                folder.write_text(f"MemTotal:  868000 kB\nMemAvailable:   {megabytes * 1024} kB\n")
                if enough:
                    ENOUGH_MEMORY()
                else:
                    self.assertRaisesRegex(control.DockerError, "Not enough memory", ENOUGH_MEMORY)
            self.assertRaisesRegex(control.DockerError, "for a download: 249 MB available, 250 MB", ENOUGH_MEMORY, "a download")

    def test_bad_settings_are_refused(self):
        origin = self.folders()
        origin.write_text('set sv_hostname "FFA"\n')
        good = {**self.FORM, **self.NEW}
        for change in (dict(name=""), dict(name=" "), dict(name='a"; quit'), dict(name="a;b"), dict(name="a\\b"), dict(name="a\nset x 1"),
                       dict(name="a" * 65), dict(name=5), dict(name=None), dict(top='"'), dict(tags="\r"), dict(bottom="\u2028"),
                       dict(owner=""), dict(owner="1" * 17), dict(owner="76561198000000001\n"), dict(slots="16"), dict(slots=True),
                       dict(slots=1), dict(slots=65), dict(join=None), dict(join="with space"), dict(join='"'), dict(join="a" * 33),
                       dict(rcon="short"), dict(rcon="a" * 65), dict(stats="quote\"quote"), dict(private="\u043f\u0430\u0440\u043e\u043b\u044c\u043f\u0430\u0440\u043e\u043b\u044c"),
                       dict(private="new\nlines-here"), dict(source=6379), dict(source="27960"), dict(source=[27960]), dict(source="../ffa"),
                       dict(exec="x"), dict(mode="../ffa"), dict(mode=None), dict(mode=[]), dict(title=""), dict(title=" "), dict(title="a" * 25),
                       dict(title='"'), dict(title=5), dict(title="a\nb")):
            self.assertTrue(self.create(**{**good, **change})[1], change)
        partial = dict(good)
        del partial["stats"]
        self.assertTrue(self.create(**partial)[1])
        self.assertEqual(list((self.project / "instances").glob("*-*")), [])
        self.assertEqual((self.calls, self.commands), ([], []))
        # Passwords stay out of the log and the snapshot.
        self.assertIsNone(self.create(**good)[1])
        self.assertNotIn("rcon-password", json.dumps(self.snapshot()))

    def test_unknown_requests_are_ignored(self):
        self.assertEqual(self.ask(b"", b"\xff", b"stop", b"stop redis", b"stop 6379", b"stop 27960 27961", b"stop  27960",
                                  b"stop 27960\n", b"kill 27960", b"STOP 27960", b"start ../27960", b"restart 027960",
                                  b"start 27963 27960", b"start 27963 {}", b"start 27963 ", b"create", b"create ",
                                  b"create 5", b"create []", b"create {", b"create 27963 {}", b"delete 27966", b"start 27966"), [])
        self.assertIsNone(self.control.created)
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
        self.assertEqual(data["states"], {"27960": "running", "27962": "exited"})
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
        self.assertEqual(control.STANDARD, found)
        self.assertEqual({path.name for path in (ROOT / "servers").iterdir()}, set(control.MODES))
        sys.path.insert(0, str(ROOT / "monitor"))
        self.addCleanup(sys.path.remove, str(ROOT / "monitor"))
        import monitor
        self.assertEqual({port: control.MODES[name] for port, name in found.items()}, monitor.SERVERS)
        # Every published port is behind the country filter, in both places that name the range.
        first, last = control.PORTS[0], control.PORTS[-1]
        self.assertLessEqual(found.keys(), set(control.PORTS))
        self.assertIn(f'GEOBLOCK_PORTS="{first}:{last} {first + 1000}:{last + 1000}"',
                      (ROOT / "geoblock/geoblock.conf").read_text(encoding="utf-8"))
        self.assertIn(f"--dport {first}:{last} ", (ROOT / "geoblock/geoblock.sh").read_text(encoding="utf-8"))
        bases = set()
        for name in found.values():
            bases.add(re.search(r'qlx_redisDatabase "(\d+)"', (ROOT / "servers" / name / "server.cfg").read_text(encoding="utf-8"))[1])
            self.assertIn(f"\nservers/{name}/secret.cfg\n", (ROOT / ".gitignore").read_text(encoding="utf-8"))
        self.assertEqual(len(bases), len(found))
        self.assertFalse(set(map(int, bases)) & set(control.DATABASES))
        for line in ("instances/", "servers/*/secret.cfg.previous"):
            self.assertIn(f"\n{line}\n", (ROOT / ".gitignore").read_text(encoding="utf-8"))

    def test_group_of_the_panel(self):
        self.assertEqual(control.monitor_gid(), 1000)
        for text, gid in (("# MONITOR_GID=5\n", 1000), ("A=1\nMONITOR_GID=1001\n", 1001), ('MONITOR_GID="7"', 7)):
            (self.project / ".env").write_text(text)
            self.assertEqual(control.monitor_gid(), gid)


def event(action, second, container="ffa-id", service="ffa", **details):
    return {"Action": action, "timeNano": second * 10**9 + 5,
            "Actor": {"ID": container, "Attributes": {"com.docker.compose.service": service, **details}}}


class FakeRedis:
    """The few commands that people.py needs."""
    def __init__(self, data):
        self.data, self.number, self.log = data, 0, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    keys, together = people.Redis.keys, people.Redis.together

    def __call__(self, name, *args):
        base = self.data.setdefault(self.number, {})
        self.log.append(name)
        if name == "SELECT":
            self.number = args[0]
        elif name == "SCAN":
            pattern = re.compile(re.escape(args[2]).replace(re.escape("*"), ".*"))
            return ["0", [key for key in base if pattern.fullmatch(key)]]
        elif name == "GET":
            return base.get(args[0])
        elif name == "SET":
            base[args[0]] = str(args[1])
        elif name == "TYPE":
            return {list: "list", dict: "hash", str: "string"}.get(type(base.get(args[0])), "none")
        elif name == "LINDEX":
            return base[args[0]][args[1]]
        elif name == "ZCARD":
            return len(base.get(args[0], {}))
        elif name == "ZADD":
            base.setdefault(args[0], {})[str(args[2])] = args[1]
        elif name == "ZRANGEBYSCORE":
            rows = sorted((score, member) for member, score in base.get(args[0], {}).items() if score >= args[1])
            return [str(value) for score, member in rows for value in (member, score)]
        elif name == "HSET":
            base.setdefault(args[0], {}).update(zip(args[1::2], args[2::2]))
        elif name == "HGET":
            return base.get(args[0], {}).get(args[1])
        elif name == "EXEC":
            return []


class PeopleTests(unittest.TestCase):
    OWNER, ADMIN, OTHER = "76561198000000001", "76561198000000002", "76561198000000003"

    def setUp(self):
        self.data = {0: {f"minqlx:players:{self.ADMIN}": ["^1Ad^7min", "old"], f"minqlx:players:{self.ADMIN}:permission": "3",
                         f"minqlx:players:{self.OTHER}:permission": "0", "minqlx:players:1:permission": "5"}}
        self.redis = FakeRedis(self.data)
        self.bases, self.owners = {0: [27960], 6: [27961, 27966]}, {27960: self.OWNER, 27961: "", 27966: self.OTHER}

    def list(self, access=""):
        return people.listing(self.redis, self.bases, self.owners, access)

    def test_listing(self):
        access = f"# {self.OTHER}|admin\n{self.ADMIN}|mod\n 76561198000000009 | BAN  # rude\n0|admin\n"
        found = self.list(access)
        self.assertEqual({steam: (p["name"], p["levels"], p["owner"], p["role"]) for steam, p in found.items()},
                         {self.ADMIN: ("Admin", {27960: 3}, [], "mod"), self.OWNER: ("", {}, [27960], ""), self.OTHER: ("", {}, [27966], ""),
                          "76561198000000009": ("", {}, [], "ban")})

    def test_ban(self):
        form = dict(steam=self.ADMIN, ports=[27960, 27966], seconds=3600, reason="Грубость ")
        people.ban(self.redis, form, self.bases, self.owners)
        bans = self.list()[self.ADMIN]["bans"]
        # Two servers with one database are banned together.
        self.assertEqual(({port: ban["reason"] for port, ban in bans.items()}), {27960: "Грубость", 27961: "Грубость", 27966: "Грубость"})
        self.assertAlmostEqual(bans[27960]["end"], time.time() + 3600, delta=5)
        base = f"minqlx:players:{self.ADMIN}:bans"
        # As minqlx-plugins/ban.py reads it.
        record = self.data[0][base + ":0"]
        self.assertEqual(set(record), {"expires", "reason", "issued", "issued_by"})
        plugin = (ROOT / "minqlx-plugins/ban.py").read_text(encoding="utf-8")
        self.assertIn(f'TIME_FORMAT = "{people.TIME_FORMAT}"', plugin)
        self.assertIn(f'PLAYER_KEY = "{people.KEY}"', plugin)
        # A shorter one takes the place of the longer one.
        people.ban(self.redis, dict(form, seconds=60, ports=[27960]), self.bases, self.owners)
        self.assertEqual([number for number, _ in people.active(self.redis, self.ADMIN, time.time())], ["1"])
        people.unban(self.redis, dict(steam=self.ADMIN, ports=[27960, 27961]), self.bases)
        self.assertEqual(self.list()[self.ADMIN]["bans"], {})
        self.assertEqual(len(self.data[0][base]), 2)

    def test_not_everybody(self):
        good = dict(steam=self.ADMIN, ports=[27960], seconds=3600, reason="")
        for change in (dict(steam="7"), dict(steam=5), dict(ports=[1]), dict(ports=[]), dict(ports="27960"), dict(ports=[True]), dict(seconds=1), dict(seconds=1e4),
                       dict(seconds=10 ** 10), dict(reason='a"b'), dict(reason="a;b"), dict(reason="a\nb"), dict(reason="x" * 101), dict(reason=None),
                       dict(steam=self.OWNER), dict(steam=self.OTHER, ports=[27960, 27966])):
            with self.assertRaises(people.PeopleError, msg=str(change)):
                people.ban(self.redis, {**good, **change}, self.bases, self.owners)
        people.set_level(self.redis, dict(steam=self.ADMIN, ports=[27960], level=5), self.bases)
        self.assertRaisesRegex(people.PeopleError, "all the permissions", people.ban, self.redis, good, self.bases, self.owners)
        self.assertNotIn("ZADD", self.redis.log)
        for level in (6, -1, "2", None, True, 2.0):
            with self.assertRaises(people.PeopleError, msg=str(level)):
                people.set_level(self.redis, dict(steam=self.ADMIN, ports=[27960], level=level), self.bases)

    def test_access(self):
        text = f"# The list\r\n{self.ADMIN}|mod\r\n{self.OTHER}|ban\n{self.ADMIN}|admin\n"
        self.assertEqual(people.with_role(text, self.ADMIN, "mod"), f"# The list\r\n{self.ADMIN}|mod\r\n{self.OTHER}|ban\n")
        self.assertEqual(people.with_role(text, self.OTHER, ""), f"# The list\r\n{self.ADMIN}|mod\r\n{self.ADMIN}|admin\n")
        self.assertEqual(people.with_role("# end", self.OWNER, "admin"), f"# end\n{self.OWNER}|admin\n")
        self.assertEqual(people.with_role(text, self.OWNER, ""), text)

    def test_protocol(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        with patch.object(people.socket, "create_connection", lambda *args: ours), people.Redis("192.0.2.1") as redis:
            theirs.sendall("+OK\r\n:7\r\n$-1\r\n$4\r\nя\r\n\r\n*2\r\n$1\r\na\r\n*0\r\n-ERR no\r\n".encode())
            self.assertEqual([redis("SET", "ключ", 5), redis("A"), redis("A"), redis("A"), redis("A")], ["OK", 7, None, "я\r\n", ["a", []]])
            self.assertRaisesRegex(people.PeopleError, "ERR no", redis, "A")
            self.assertTrue(theirs.recv(200).startswith("*3\r\n$3\r\nSET\r\n$8\r\nключ\r\n$1\r\n5\r\n".encode()))
            theirs.shutdown(socket.SHUT_WR)
            self.assertRaisesRegex(people.PeopleError, "does not answer", redis, "A")

    def test_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, copied = Path(tmp), []
            for mode, text in (("ffa", f'set qlx_owner "{self.OWNER}"\n'), ("duel", 'set qlx_redisDatabase "9"\n'), ("ca", 'set qlx_redisAddress "elsewhere"\n'), ("tdm", 'set qlx_redisDatabase "9"\n')):
                (project / "servers" / mode).mkdir(parents=True)
                (project / "servers" / mode / "secret.cfg").write_text(text)
                (project / "servers" / mode / "server.cfg").write_bytes((ROOT / "servers" / mode / "server.cfg").read_bytes())
            (project / "access.txt").write_text(f"{self.OTHER}|ban\n")
            def outside(command, timeout):
                copied.append(command[0])
                Path(command[-1]).write_bytes(Path(command[-2]).read_bytes())
            with patch.object(control, "PROJECT", project), patch.object(control, "containers", dict), patch.object(control, "outside", outside), \
                    patch.object(control, "redis_address", lambda: "192.0.2.1"), patch.object(control.people, "Redis", lambda address: self.redis), \
                    patch.object(control.os, "chown", lambda *args: None, create=True):
                panel = control.Control(project, 1000)
                def ask(**form):
                    panel.people(dict(form, request="r"))
                    return json.loads((project / "people.json").read_text(encoding="utf-8"))
                answer = ask(do="list")
                self.assertEqual((answer["ports"], answer["error"], answer["people"][self.OTHER]["role"]), ([27960, 27962, 27963], None, "ban"))
                self.assertEqual(list(panel.log), [])
                answer = ask(do="rights", steam=self.ADMIN, ports=[27960, 27962], level=2, role="admin")
                self.assertEqual((answer["people"][self.ADMIN]["levels"], answer["people"][self.ADMIN]["role"]), ({"27960": 2, "27962": 2, "27963": 2}, "admin"))
                ask(do="unban", steam=self.OTHER, ports=[], role="")
                self.assertEqual((project / "access.txt").read_text(), f"{self.ADMIN}|admin\n")
                ask(do="ban", steam=self.OTHER, ports=[27962], seconds=60, reason="x", name="^1Some\none")
                self.assertEqual([(e["action"], e["port"], e["name"], e["ports"], e["details"]) for e in panel.log],
                                 [("rights", None, "Admin", [27960, 27962, 27963], [2, "admin"]), ("unban", None, self.OTHER, [], []), ("ban", None, "Someone", [27962, 27963], [60, "x"])])
                with self.assertLogs(level="ERROR"):
                    self.assertIn("Unknown", ask(do="drop")["error"])
                    self.assertIn("role", ask(do="rights", steam=self.OTHER, ports=[], role="ban")["error"])
                self.assertEqual((len(panel.log), copied), (3, ["cp", "cp"]))


class WhitelistTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.commands = Path(tmp.name), []
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"ban_seconds": 300, "whitelist": ["127.0.0.1", "192.0.2.0/24", "wrong"], "unknown": [1]}))
        def outside(command, timeout):
            self.commands.append(command[0])
            if command[0] == "install":
                Path(command[-1]).write_bytes(Path(command[-2]).read_bytes())
            else:
                os.replace(command[-2], command[-1])
        for change in (patch.object(whitelist, "CONFIG", self.config), patch.object(whitelist, "outside", outside),
                       patch.object(whitelist, "ssh_clients", lambda: ["192.0.2.7", "198.51.100.7"])):
            change.start()
            self.addCleanup(change.stop)

    def test_change(self):
        change = lambda action, address: whitelist.change(self.root, dict(do=action, address=address))
        self.assertTrue(change("add", " 198.51.100.7 "))
        self.assertTrue(change("add", "203.0.113.9/24"))
        self.assertTrue(change("remove", "wrong"))
        # Everything else in the file stays.
        self.assertEqual(json.loads(self.config.read_text()), {"ban_seconds": 300, "whitelist": ["127.0.0.1", "192.0.2.0/24", "198.51.100.7", "203.0.113.0/24"], "unknown": [1]})
        self.assertEqual(whitelist.listing()["ssh"], {"192.0.2.7": ["192.0.2.0/24"], "198.51.100.7": ["198.51.100.7"]})
        self.assertEqual((self.commands, [path.name for path in self.root.iterdir()]), (["install", "mv"] * 3, ["config.json"]))
        before = self.config.read_text()
        for action, address, error in (("add", "192.0.2.5", "Already in the list: 192.0.2.0/24"), ("add", "10.0.0.0/15", "too large"), ("add", "::1", "Not an IPv4"), ("add", "1.2.3", "Not an IPv4"),
                                       ("add", "", "Not an IPv4"), ("remove", "192.0.2.1", "no such entry"), ("add", 7, "Unknown"), ("drop", "192.0.2.1", "Unknown")):
            self.assertRaisesRegex(whitelist.WhitelistError, error, change, action, address)
        with patch.object(whitelist, "MOST", 4):
            self.assertRaisesRegex(whitelist.WhitelistError, "full", change, "add", "10.0.0.1")
        self.assertEqual(self.config.read_text(), before)
        self.config.write_text("{")
        self.assertRaisesRegex(whitelist.WhitelistError, "Cannot read", change, "list", None)
        self.config.write_text("{}")
        self.assertEqual(whitelist.read()[1], ["127.0.0.1"])

    def test_requests(self):
        with patch.object(control, "PROJECT", self.root), patch.object(control.os, "chown", lambda *args: None, create=True):
            panel = control.Control(self.root, 1000)
            def ask(**form):
                panel.whitelist(dict(form, request="r"))
                return json.loads((self.root / "whitelist.json").read_text(encoding="utf-8"))
            self.assertEqual(ask(do="list")["ssh"], {"192.0.2.7": ["192.0.2.0/24"], "198.51.100.7": []})
            self.assertEqual(list(panel.log), [])
            with self.assertLogs(level="INFO") as logged:
                self.assertIn("198.51.100.7", ask(do="add", address="198.51.100.7")["entries"])
                self.assertIn("Already", ask(do="add", address="198.51.100.7")["error"])
            self.assertIn("INFO:root:whitelist: add 198.51.100.7", logged.output)
            self.assertEqual([entry["action"] for entry in panel.log], ["white-add"])
            self.assertNotIn("198.51.100.7", json.dumps(list(panel.log)))


class SshTests(unittest.TestCase):
    def test_only_those_who_logged_in(self):
        titles = {"1": "sshd-session: me [priv]", "2": "sshd-session: me@pts/0", "3": "sshd-session: root [priv]", "4": "sshd-auth: root [net]", "5": "sshd: tunnel", "6": "sshd: root [net]",
                  "7": "sshd: /usr/sbin/sshd -D [listener] 1 of 10-100 startups", "8": "sshd: v6@notty", "9": "curl"}
        rows = [("192.0.2.1:22", "198.51.100.1:5000", "sshd-session", (2, 1)), ("192.0.2.1:22", "198.51.100.2:5000", "sshd-auth", (4, 3)),
                ("[::ffff:192.0.2.1]:22", "[::ffff:198.51.100.3]:5000", "sshd", (5,)), ("192.0.2.1:22", "198.51.100.4:5000", "sshd", (6, 7)),
                ("[2001:db8::1]:22", "[2001:db8::2]:5000", "sshd", (8,)), ("127.0.0.1:5000", "127.0.0.1:8787", "sshd", (5,)), ("192.0.2.1:5000", "198.51.100.5:443", "curl", (9,))]
        text = "".join(f'0      0      {local} {peer} users:({",".join(f"({chr(34)}{name}{chr(34)},pid={pid},fd=4)" for pid in pids)})   \n' for local, peer, name, pids in rows) + "0 0 192.0.2.1:8 192.0.2.2:9\n"
        with patch.object(whitelist.subprocess, "run", lambda *args, **more: SimpleNamespace(stdout=text)), patch.object(whitelist, "title", titles.get):
            self.assertEqual(whitelist.ssh_clients(), ["198.51.100.1", "198.51.100.3"])
            # The panel is open through the one of the process 5, then through none.
            self.assertEqual(whitelist.tunnel(), "198.51.100.3 5000 192.0.2.1 22")
            text = text.replace("127.0.0.1:8787", "127.0.0.1:8786")
            self.assertEqual(whitelist.tunnel(), "198.51.100.1 5000 192.0.2.1 22")
            # Broken an hour ago, but the system does not know yet.
            text = text.split("\n")
            text[0] += " cubic rto:204 lastsnd:3600000 lastrcv:3600000 lastack:3600000"
            text = "\n".join(text)
            self.assertEqual(whitelist.tunnel(), "198.51.100.3 5000 192.0.2.1 22")
        with patch.object(whitelist.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual((whitelist.ssh_clients(), whitelist.tunnel()), ([], None))


class ShieldTests(unittest.TestCase):
    def setUp(self):
        self.commands, self.finished, self.on, self.work, self.error = [], [], False, None, None
        def outside(command, timeout):
            self.commands.append(command)
            if self.error:
                raise RuntimeError(self.error)
            self.on = True
        def memory(purpose):
            self.commands.append(purpose)
        for change in (patch.object(shield, "outside", outside), patch.object(shield, "works", lambda: self.on), patch.object(shield, "FOLDER", ROOT),
                       patch.object(shield, "UNIT_FILE", ROOT / "absent"), patch.object(shield.shutil, "which", lambda name: name),
                       patch.object(shield.whitelist, "tunnel", lambda: "198.51.100.1 5000 192.0.2.1 22")):
            change.start()
            self.addCleanup(change.stop)
        self.shield = shield.Shield(ROOT, lambda: self.work, memory, lambda *args: self.finished.append((args[0], args[2])))

    def ask(self):
        self.shield.request({"install": True})
        end = time.monotonic() + 5
        while self.shield.busy and time.monotonic() < end:
            time.sleep(.01)
        return self.shield.state()

    def test_install(self):
        self.assertEqual(self.shield.state(), dict(on=False, stopped=False, able=True, busy=None, answer=None))
        self.shield.request({"install": 1, "more": 2})
        self.assertEqual(self.commands, [])
        state = self.ask()
        self.assertEqual((state["on"], state["answer"]["error"], self.finished), (True, None, [("filter-install", None)]))
        self.assertEqual(self.commands, ["the filter", ["env", "SSH_CONNECTION=198.51.100.1 5000 192.0.2.1 22", "nice", "bash", str(ROOT / "install.sh"), "--add-filter"]])
        with self.assertLogs(level="ERROR"):
            self.assertIn("already", self.ask()["answer"]["error"])

    def test_refusals(self):
        with self.assertLogs(level="ERROR"):
            self.work = "start 27960"
            self.assertIn("busy: start 27960", self.ask()["answer"]["error"])
            self.work, self.error = None, "No connection"
            self.assertEqual((self.ask()["answer"]["error"], self.finished[-1]), ("No connection", ("filter-install", "No connection")))
            self.commands.clear()
            with patch.object(shield.shutil, "which", lambda name: None), patch.object(shield.shutil, "disk_usage", lambda path: SimpleNamespace(free=1 << 30)):
                self.assertIn("1024 MB free", self.ask()["answer"]["error"])
            with patch.object(shield, "FOLDER", Path("/elsewhere")):
                self.assertFalse(self.shield.state()["able"])
                self.assertIn("by hand", self.ask()["answer"]["error"])
        self.assertEqual(self.commands, ["the filter"])

    def test_works(self):
        works = shield.works
        self.doCleanups()
        for text, code, expected in (("", 0, False), ("xdp-rate-limit@eth0.service loaded active running Smart XDP\n", 0, True), ("xdp-rate-limit@eth0.service loaded failed failed Smart XDP\n", 0, False), ("", 1, None)):
            with patch.object(shield.subprocess, "run", lambda *args, **more: SimpleNamespace(stdout=text, returncode=code)):
                self.assertEqual(shield.works(), expected)


class LogTests(unittest.TestCase):
    def test_limit(self):
        """Docker would keep everything the game has ever printed."""
        text = (ROOT / "compose.yml").read_text(encoding="utf-8")
        self.assertEqual(text.count("image: *ql-image"), text.count("logging: *logging"))
        for config, endless in ((dict(Type="json-file", Config={}), True), (dict(Type="json-file", Config=None), True),
                                (dict(Type="json-file", Config={"max-size": "10m"}), False), (dict(Type="journald", Config={}), False)):
            with patch.object(control, "docker", lambda *args, **more: {"HostConfig": {"LogConfig": config}}):
                self.assertEqual(control.endless_log({"Id": "a"}), endless, config)


class GeoblockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files, self.cache = self.root / "geoblock", self.root / "cache"
        self.files.mkdir()
        (self.files / "geoblock.conf").write_bytes((ROOT / "geoblock/geoblock.conf").read_bytes())
        self.default = geoblock.read_rules(self.files / "geoblock.conf")[0]
        self.commands, self.paused, self.finished, self.on, self.fail = [], [], [], False, None
        def outside(command):
            self.commands.append(command[-1])
            if self.fail == command[-1]:
                self.fail = None
                raise RuntimeError("No Docker")
            if command[-1] in ("install", "uninstall"):
                self.on = command[-1] == "install"
            if command[-1] == "install":
                self.lists(*geoblock.read_rules(self.files / "panel.conf")[0] or self.default)
        def paused():
            self.paused.append(1)
            return control.nullcontext()
        for change in (patch.object(geoblock, "outside", outside), patch.object(geoblock, "CACHE", self.cache),
                       patch.object(geoblock, "UNIT_FILE", self.root / "unit"), patch.object(geoblock, "rules_work", lambda folder: self.on),
                       patch.object(geoblock.shutil, "which", lambda name: name), patch.object(geoblock.os, "chown", lambda *args: None, create=True)):
            change.start()
            self.addCleanup(change.stop)
        self.geo = geoblock.Geoblock(self.root, self.root, 1000, paused)

    def lists(self, *codes):
        for family in ("v4", "v6"):
            (self.cache / family).mkdir(parents=True, exist_ok=True)
            for code in codes:
                (self.cache / family / f"{code}.zone").touch()

    def ask(self, **form):
        """Carry out a request and return its error."""
        if "refresh" not in form:
            form = dict(dict(on=True, countries="ru lv", sample=False), **form)
        with self.assertLogs(level="INFO"):
            geoblock.logging.info("start")
            self.geo.carry_out("abc", None if "refresh" in form else form, lambda *result: self.finished.append(result))
        self.assertEqual(self.geo.answer["request"], "abc")
        self.assertEqual(self.finished[-1][2], self.geo.answer["error"])
        return self.geo.answer["error"]

    def test_on_change_off(self):
        self.assertEqual((self.geo.state()["on"], self.geo.state()["countries"]), (False, self.default))
        self.assertIsNone(self.ask(allow="192.0.2.7 # me\n\n2001:db8::/32"))
        state = self.geo.state()
        self.assertEqual((state["on"], state["countries"], state["missing"], state["allow"]), (True, ["lv", "ru"], [], "192.0.2.7 # me\n\n2001:db8::/32\n"))
        self.assertEqual((self.commands, len(self.paused)), (["install"], 1))
        # All the lists are there: the filter keeps on banning.
        self.assertIsNone(self.ask(countries="ru", sample=True))
        self.assertEqual((len(self.paused), self.geo.state()["sample"]), (1, True))
        self.assertIn("GEOBLOCK_SAMPLE_GID=1000", (self.files / "panel.conf").read_text())
        self.assertIsNone(self.ask(on=False))
        self.assertEqual([action for action, _, _ in self.finished], ["geo-on", "geo-change", "geo-off"])
        self.assertEqual((self.commands, self.geo.state()["on"]), (["install", "install", "uninstall"], False))
        # Kept for the next time. Nothing to do on the host.
        self.assertIsNone(self.ask(on=False, countries="ru"))
        self.assertEqual((len(self.commands), self.geo.state()["countries"]), (3, ["ru"]))

    def test_choice_of_the_project(self):
        self.ask()
        self.assertTrue((self.files / "panel.conf").exists())
        self.assertIsNone(self.ask(countries=" ".join(self.default), allow=""))
        self.assertEqual([path.name for path in self.files.iterdir()], ["geoblock.conf"])

    def test_failure_brings_the_previous_state_back(self):
        self.fail = "install"
        self.assertEqual(self.ask(allow="192.0.2.7"), "No Docker")
        self.assertEqual(([path.name for path in self.files.iterdir()], self.commands), (["geoblock.conf"], ["install", "uninstall"]))
        self.assertIsNone(self.ask())
        del self.commands[:]
        self.fail = "install"
        self.assertEqual(self.ask(countries="de"), "No Docker")
        self.assertEqual((self.geo.state()["countries"], self.commands, self.on), (["lv", "ru"], ["install", "install"], True))

    def test_wrong_forms(self):
        for form in (dict(countries=""), dict(countries="ru;reboot"), dict(countries="RU"), dict(countries=["ru"]), dict(on=1), dict(sample=None), dict(more=1),
                     dict(allow=5), dict(allow="0.0.0.0/0"), dict(allow="::/0"), dict(allow="$(reboot)"), dict(allow="300.1.1.1"),
                     dict(allow="# \0"), dict(allow="# " + "x" * 5000)):
            self.assertIsNotNone(self.ask(**form), form)
        self.assertEqual((self.commands, [path.name for path in self.files.iterdir()]), ([], ["geoblock.conf"]))
        # The rules of another copy of the project.
        (self.root / "unit").write_text('ExecStart=/bin/bash "/srv/qlds/geoblock/geoblock.sh" apply')
        self.assertIn("another copy", self.ask())

    def test_long_list_of_exceptions_stays(self):
        text = "192.0.2.7\n" * 1000
        (self.files / "allow.txt").write_text(text)
        self.assertIsNone(self.geo.state()["allow"])
        self.assertIsNone(self.ask())
        self.assertEqual((self.files / "allow.txt").read_text(), text)

    def test_lists(self):
        self.lists("ru")
        self.assertEqual(len(self.geo.state()["missing"]), len(self.default) - 1)
        self.assertIn("is off", self.ask(refresh=True))
        self.on = True
        self.geo.look()
        os.utime(self.cache / "v4/ru.zone", (0, 0))
        self.assertIn("not downloaded", self.ask(refresh=True))
        self.geo.busy = dict(time=time.time() - 60, on=True, refresh=True)
        self.assertEqual((self.geo.state()["busy"]["ready"], self.geo.state()["busy"]["total"]), (0, len(self.default)))
        self.geo.request({"request": "x", "refresh": True}, None)
        self.assertIn("not over", self.geo.state()["answer"]["error"])

    def test_rules(self):
        rules = "-N QLDS-GEO\n-A DOCKER-USER -j QLDS-GEO\n-A QLDS-GEO -p udp -m set ! --match-set qlds-geo4 src -j DROP\n"
        for text, code, known in ((rules, 0, True), (rules.replace("-A DOCKER-USER -j QLDS-GEO\n", ""), 0, False), ("-N QLDS-GEO\n", 0, False), ("", 4, None)):
            with patch.object(geoblock.subprocess, "run", lambda *args, **options: SimpleNamespace(returncode=code, stdout=text)):
                self.assertIs(RULES_WORK(self.root), known)

    def test_request(self):
        panel, asked = control.Control(self.root, 1000), []
        with patch.object(panel.geoblock, "request", lambda form, finished: asked.append(form) or finished("geo-on", 1, None)):
            for request in (b'geoblock {"on":true}', b"geoblock", b"geoblock []", b"geoblock {"):
                panel.request(request)
        self.assertEqual((asked, [(e["port"], e["action"]) for e in panel.log]), ([{"on": True}], [(None, "geo-on")]))
        self.assertIn('PROJECT / "geoblock", PROJECT / backup.FOLDER, PROJECT / host.FOLDER])', (ROOT / "control/control.py").read_text(encoding="utf-8"))

    def test_panel_knows_the_countries_of_the_project(self):
        script = (ROOT / "monitor/geoblock.js").read_text(encoding="utf-8")
        every, europe = [" ".join(re.findall('"([A-Z ]{20,})"', part)).lower().split() for part in script.partition("const GEO_BYTES")[0].split("const GEO_EUROPE")]
        self.assertEqual(sorted(europe), self.default)
        self.assertEqual(set(self.default) - set(every), set())
        self.assertIn(f"const GEO_BYTES = {geoblock.ALLOW_SIZE};", script)
        self.assertIn("geoblock/panel.conf", (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())


RUN = subprocess.run
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false"]


class UpkeepTests(unittest.TestCase):
    """With real repositories: the one of the project and a copy of it on a host."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin, self.project = self.root / "origin", self.root / "qlds"
        self.git(self.root, "init", "-q", "-b", "master", str(self.origin))
        self.release("First", {"compose.yml": "one", "README.md": "text", ".gitignore": ".env\naccess.txt\nbackups/*\ninstances/\nmonitor-local/\nservers/*/secret.cfg\nnew.cfg\n"})
        self.git(self.root, "clone", "-q", str(self.origin), str(self.project))
        self.git(self.project, "config", "core.autocrlf", "false")
        self.panel, self.redis = {"history.db": b"rows"}, b"redis"
        self.docker_calls, self.units, self.runs, self.done = [], [], False, []
        for change in (patch.object(backup.os, "chown", lambda *args: None, create=True), patch.object(backup, "docker", self.docker),
                       patch.object(backup, "FILTER", self.root / "filter.json"), patch.object(control, "PROJECT", self.project),
                       patch.object(update, "outside", lambda command, timeout, uid: RUN(command[3:], check=True, capture_output=True)),
                       patch.object(update, "start_unit", lambda project, command: self.units.append(command)),
                       patch.object(update, "unit_runs", lambda: self.runs), patch.object(update.time, "sleep", lambda seconds: None)):
            change.start()
            self.addCleanup(change.stop)
        self.upkeep = update.Upkeep(self.project, 1000, lambda: False, lambda: None, lambda *entry: self.done.append(entry))

    def git(self, folder, *arguments):
        return RUN([*GIT, "-C", str(folder), *arguments], check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def release(self, subject, files):
        for name, text in files.items():
            (self.origin / name).write_bytes(text.encode())
        self.git(self.origin, "add", "-f", ".")
        self.git(self.origin, "commit", "-q", "-m", subject)
        return self.git(self.origin, "rev-parse", "HEAD")

    def docker(self, *arguments, data=None, timeout=600):
        self.docker_calls.append(arguments[0])
        if arguments[0] == "ps":
            return b"panel running\n" if "label=com.docker.compose.service=monitor" in arguments else b"redis running\n"
        if arguments[0] == "inspect":
            return b"sha256:old qlds-monitor\n"
        if arguments[:2] == ("image", "inspect"):
            raise backup.BackupError("No such image")
        return b"archive" if arguments[0] == "run" else self.redis if arguments[0] == "cp" else b""

    def put(self, files):
        for name, text in files.items():
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).write_bytes(text.encode())

    def head(self):
        return self.git(self.project, "rev-parse", "HEAD")

    def status(self):
        return update.read_status(self.project)

    def test_backup(self):
        own = {".env": "MONITORING=1", "access.txt": "admins", "servers/ffa/secret.cfg": "set password 1", "instances/duel-27966/secret.cfg": "two",
               "instances/compose.json": "{}", "monitor-local/password": "secret", "minqlx-plugins/mine.py": "mine"}
        self.put({**own, "monitor-local/city.mmdb": "large", "README.md": "edited", "backups/redis-1.rdb": "old"})
        name = backup.create(self.project, 1000)
        path = self.project / "backups" / name
        self.assertTrue(backup.NAME.fullmatch(name))
        manifest, files = backup.unpack(path)
        self.assertEqual(manifest["commit"], self.head())
        self.assertEqual({key[8:]: value[0].decode() for key, value in files.items() if key.startswith("project/")}, own)
        self.assertEqual((files["panel.tar"][0], files["redis.tar"][0]), (b"archive", b"redis"))
        self.assertIn(b"+edited", files["changes.patch"][0])
        self.assertNotIn("host/xdp-rate-limit.json", files)
        # The files of another host, whose servers of today step aside.
        other = self.root / "other"
        (other / "instances/ca-27967").mkdir(parents=True)
        (other / "backups").mkdir()
        backup.put_files(other, manifest, files)
        self.assertEqual({key: (other / key).read_text() for key in own}, own)
        self.assertFalse((other / "instances/ca-27967").exists())
        self.assertTrue(next((other / "backups").glob("instances-*/ca-27967")).is_dir())
        # Only the last ones stay, and nothing else is touched.
        for day in range(10, 18):
            (path.parent / f"qlds-202601{day}-000000.tar.gz").write_bytes(b"")
        backup.create(self.project, 1000)
        self.assertEqual(len(backup.saved(self.project)), backup.KEEP)
        self.assertTrue((path.parent / "redis-1.rdb").is_file())
        # The one that is about to be restored is not lost either.
        needed = path.parent / "qlds-20250101-000000.tar.gz"
        needed.write_bytes(b"")
        backup.create(self.project, 1000, needed)
        self.assertTrue(needed.is_file())

    def test_failed_backup_leaves_nothing(self):
        def broken(*arguments, **options):
            if arguments[0] == "exec":
                raise backup.BackupError("Redis is loading")
            return self.docker(*arguments, **options)
        with patch.object(backup, "docker", broken), self.assertRaisesRegex(backup.BackupError, "loading"):
            backup.create(self.project, 1000)
        self.assertEqual(list((self.project / "backups").iterdir()), [])

    def test_wrong_backup(self):
        path = self.root / "wrong.tar.gz"
        for name in ("project/../../etc/passwd", "/etc/passwd", "project/.git/config", "project/a"):
            with tarfile.open(path, "w:gz") as archive:
                archive.addfile(tarfile.TarInfo(name), io.BytesIO())
            with self.assertRaises(backup.BackupError, msg=name):
                backup.unpack(path)
        path.write_bytes(b"not an archive")
        self.assertRaises(backup.BackupError, backup.unpack, path)

    def test_data_of_the_panel(self):
        old, new = self.root / "old", self.root / "new"
        old.mkdir()
        new.mkdir()
        database = sqlite3.connect(old / "history.db")
        self.addCleanup(database.close)
        database.execute("PRAGMA journal_mode=WAL")
        with database:
            database.execute("CREATE TABLE a(b)")
            database.execute("INSERT INTO a VALUES (7)")
        for name in ("password", "telegram.json", "city-2026-12.mmdb", ".volume"):
            (old / name).write_text(name)
        (new / "history.db-wal").write_text("of another database")
        code = lambda script, folder: script.replace('Path("/data")', f"Path({str(folder)!r})").replace("/data/", folder.as_posix() + "/")
        archive = RUN([sys.executable, "-c", code(backup.SAVE, old)], check=True, stdout=subprocess.PIPE).stdout
        RUN([sys.executable, "-c", code(backup.LOAD, new)], check=True, input=archive)
        self.assertEqual({path.name for path in new.iterdir()}, {"history.db", "password", "telegram.json"})
        copy = sqlite3.connect(new / "history.db")
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT b FROM a").fetchall(), [(7,)])

    def test_new_version(self):
        self.assertEqual((update.look(self.project)["count"], update.look(self.project)["available"]), (0, True))
        self.release("Second", {"compose.yml": "two"})
        latest = self.release("Third", {"new.cfg": "of the project"})
        self.upkeep.carry_out("check", "a")
        state = self.upkeep.state()
        self.assertEqual((state["count"], state["changes"], state["latest"]["commit"], state["obstacle"]), (2, ["Third", "Second"], latest, None))
        self.assertEqual((state["answer"], self.done), (dict(request="a", error=None), []))
        self.assertLess(time.time() - state["checked"], 60)
        # Edits elsewhere are no trouble. A file that Git ignores is one, it would be lost.
        self.put({"README.md": "edited"})
        self.assertIsNone(update.obstacle(self.project))
        self.put({"new.cfg": "of the owner"})
        self.assertIn("new.cfg", update.obstacle(self.project))
        self.put({"compose.yml": "edited"})
        self.assertIn("compose.yml, new.cfg", update.obstacle(self.project))
        with self.assertLogs(level="ERROR"):
            self.upkeep.carry_out("update", "b")
        self.assertIn("compose.yml", self.upkeep.answer["error"])
        self.assertEqual(([entry[0] for entry in self.done], self.units), (["update"], []))

    def test_without_git(self):
        folder = self.root / "copied"
        folder.mkdir()
        with patch.object(backup, "git", lambda *args: b""), patch.object(update, "git", lambda *args: b""):
            self.assertEqual((update.look(folder)["available"], update.look(folder)["count"]), (False, 0))

    def test_daily_check(self):
        self.upkeep.automatic = lambda: True
        with patch.object(self.upkeep, "begin", lambda *args: self.done.append(args)):
            self.upkeep.state()
            self.assertEqual(self.done, [])
            self.upkeep.tried -= update.FIRST
            self.upkeep.state()
            self.assertEqual(self.done, [("check", None)])
            (self.project / ".git/FETCH_HEAD").write_text("just now")
            self.upkeep.seen = None
            self.upkeep.state()
            self.assertEqual(len(self.done), 1)

    def update(self, apply):
        """Run the unit. `apply` stands for the new version."""
        started = []

        def run(command, **options):
            if command[-1:] != ["apply"]:
                return RUN(command, **options)
            return SimpleNamespace(returncode=int(bool(apply())), stderr=f"Traceback\nERROR: {apply() or ''}\n")
        with self.assertLogs(level="INFO"), patch.object(update.sys, "stderr", io.StringIO()), \
                patch.object(update.subprocess, "run", run), patch.object(update, "start", lambda project: started.append(self.head())):
            try:
                update.run(self.project)
            except SystemExit:
                pass
        return started

    def test_update(self):
        before, after = self.head(), self.release("Second", {"compose.yml": "two"})
        self.put({"README.md": "edited"})
        self.upkeep.update()
        self.assertEqual((self.units, self.upkeep.state()["busy"]["step"]), (["run"], "backup"))
        # The other requests would be cut off by the restart.
        self.upkeep.begin("backup", "x")
        self.assertIn("not over", self.upkeep.answer["error"])
        self.assertEqual(self.update(lambda: None), [])
        status = self.status()
        self.assertEqual((self.head(), status["before"], status["after"], status["error"], status["step"]), (after, before, after, None, None))
        self.assertEqual((self.project / "README.md").read_text(), "edited")
        self.assertEqual(len(backup.saved(self.project)), 1)
        self.assertEqual([entry[::2] for entry in self.done], [])
        self.upkeep.state()
        self.upkeep.state()
        self.assertEqual([entry[::2] for entry in self.done], [("update", None)])

    def test_failed_update(self):
        before = self.head()
        self.release("Broken", {"compose.yml": "two"})
        self.put({"README.md": "edited"})
        self.upkeep.update()
        # The previous version starts again, from its own files.
        self.assertEqual(self.update(lambda: "The panel did not start"), [before])
        status = self.status()
        self.assertEqual((self.head(), status["error"], status["back"], status["step"]), (before, "The panel did not start", True, None))
        self.assertEqual(((self.project / "compose.yml").read_text(), (self.project / "README.md").read_text()), ("one", "edited"))
        self.assertEqual(self.docker_calls[-1], "tag")
        self.assertEqual(self.upkeep.state()["last"]["error"], "The panel did not start")

    def test_nothing_to_undo(self):
        self.upkeep.update()
        self.assertEqual(self.update(lambda: None), [])
        self.assertEqual((self.status()["error"], self.status()["back"]), ("There is no new version", None))

    def test_interrupted_update(self):
        before = self.head()
        self.release("Second", {"compose.yml": "two"})
        self.upkeep.update()
        update.write_status(self.project, before=before, image=["qlds-monitor:previous", "qlds-monitor"], step="build")
        self.git(self.project, "pull", "-q", "--ff-only")
        # After a reboot: another process, and the unit is gone.
        panel = update.Upkeep(self.project, 1000, lambda: False, lambda: None, lambda *entry: self.done.append(entry))
        self.runs = True
        for _ in range(9):
            panel.state()
        self.assertEqual(self.units, ["run"])
        self.runs = False
        with self.assertLogs(level="WARNING"):
            for _ in range(5):
                panel.state()
        self.assertEqual(self.units, ["run", "recover"])
        with patch.object(update, "start", lambda project: None), self.assertLogs(level="INFO"):
            update.undo(self.project, "The update was interrupted")
        self.assertEqual((self.head(), self.status()["back"], self.status()["step"]), (before, True, None))
        panel.state()
        self.assertEqual([entry[::2] for entry in self.done], [("update", "The update was interrupted")])
        # If that does not end either, it is not tried over and over.
        update.write_status(self.project, step="back", recovery=True)
        for _ in range(5):
            panel.state()
        self.assertEqual((len(self.units), self.status()["step"], self.status()["back"]), (2, None, False))

    def test_request(self):
        asked = []
        with patch.object(self.upkeep, "begin", lambda *args: asked.append(args)):
            for form in ({"check": True, "request": "a"}, {"backup": True}, {"update": True, "request": 5}, {"update": 1, "x": 2}, {"restore": True}, {}):
                self.upkeep.request(form)
        self.assertEqual(asked, [("check", "a"), ("backup", None), ("update", None)])
        self.upkeep.occupied = lambda: "start 27960"
        self.assertRaisesRegex(update.UpdateError, "start 27960", self.upkeep.update)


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
        self.assertEqual(text.split("\n\n", 1)[1], "Имя: hi\n[a line with a password was here]\nfrom chat: ***!\n")

    def test_logins_do_not_push_the_rest_out(self):
        """QLStats without the password: three lines a few times a second."""
        noise = "2026-12-31T10:00:00.5Z I: zauth: ZAP request ipaddress=1.2.3.4\n2026-12-31T10:00:00.5Z I: zauth: - denied (PLAIN) password=x\n"
        whole = "2026-12-31T09:00:00.1Z Traceback\n" + noise * 9000
        def docker(method, path, raw=False):
            self.paths.append(path)
            data = "".join(whole.splitlines(True)[-int(re.search("tail=([0-9]+)", path)[1]):]).encode()
            return b"\1\0\0\0" + len(data).to_bytes(4, "big") + data
        with patch.object(control, "docker", docker):
            self.assertEqual(control.read_log("ffa-id", "ffa", 500), (["2026-12-31T09:00:00.1Z Traceback"], 9000))
        self.assertEqual([re.search("tail=([0-9]+)", path)[1] for path in self.paths], ["500", "5000", "50000"])

    def test_report(self):
        reported = []
        self.crashes = control.Crashes(lambda *args: reported.append(args))
        self.saved(event("die", 1000, exitCode="1"), event("die", 1050, exitCode="1"), event("die", 2000, exitCode="0"))
        self.assertEqual(reported, [(27960, 1000)])
        (self.folder / "20260101T000000Z-duel-27999.log").touch()
        (self.folder / "20260101T000000Z-a b.log").touch()
        self.assertEqual(control.crash_list(), [dict(name="20260101T000000Z-duel-27999.log", time=1767225600, port=None),
                                                dict(name="19700101T001640Z-ffa.log", time=1000, port=27960)])

    def test_log_for_the_panel(self):
        (self.project / "servers/ffa").mkdir(parents=True)
        (self.project / "servers/ffa/secret.cfg").write_text('set g_password "letmein"\nset zmq_stats_password "abc"\n')
        self.log = ("2026-12-31T10:00:00.5Z Client from 203.0.113.17 and 198.41.0.4:27005, 127.0.0.1, 10.1.2.3, 1.2.3\n"
                    "2026-12-31T10:00:01.5Z password letmein\n\n2026-12-31T10:00:02.5Z abc \x07letmein\t^1Имя\n")
        shown = ("2026-12-31T10:00:00.5Z Client from 203.0.113.17 and x.x.x.x:27005, 127.0.0.1, 10.1.2.3, 1.2.3\n"
                 "2026-12-31T10:00:01.5Z [a line with a password was here]\n\n2026-12-31T10:00:02.5Z abc ***\t^1Имя")
        with patch.object(control, "containers", lambda: {27960: {"Id": "ffa-id"}}):
            self.assertEqual(control.log_for_panel({"port": 27960}), (shown, 0))
            # A file of an earlier version may still hold what is hidden now.
            (self.folder / "20260101T000000Z-ffa.log").write_text(self.log, encoding="utf-8")
            self.assertEqual(control.log_for_panel({"crash": "20260101T000000Z-ffa.log"}), (shown, 0))
            (self.project / "secret.log").touch()
            for form in ({"crash": "../secret.log"}, {"crash": "20260101T000000Z-duel.log"}, {"crash": 5}, {"port": 27962}, {"port": 1}, {"port": "27960"}, {}):
                self.assertRaises(control.DockerError, control.log_for_panel, form)
        long = control.logs.shown([str(n) + "ю" * 900 for n in range(1000)])
        self.assertLessEqual(len(long.encode()), control.logs.SIZE)
        self.assertEqual((long.split("\n")[-1][:3], long[1:4].isdecimal() or long[:3].isdecimal()), ("999", True))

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
