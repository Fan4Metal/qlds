import base64
import csv
import io
import importlib.util
import os
import sys
from types import SimpleNamespace
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import geography
import bootstrap
import gzip
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import zoneinfo
import commands
import health
import history
import monitor
import notify
import plans


def sample(t, drop=(30, 20000)):
    return {"version": 1, "time": t, "interval": 1, "elapsed": 1, "pass": [2, 300],
            "drop": drop, "active_sources": 3, "new_bans": 1, "dry_run": False,
            "sources": {"192.0.2.1": [0.125, 10]}}


def literals(code, start=0, inside=False):
    """(prefix, text) of the strings in JavaScript and where it ends; a value in a template is {}."""
    found, i, depth = [], start, 0
    while i < len(code):
        c = code[i]
        if code.startswith("//", i):
            i = code.index("\n", i)
        elif code.startswith("/*", i):
            i = code.index("*/", i) + 2
        elif c in "\"'`":
            j, text = i + 1, ""
            while code[j] != c:
                if c == "`" and code.startswith("${", j):
                    inner, j = literals(code, j + 2, True)
                    found += inner
                    text += "{}"
                else:
                    size = 2 if code[j] == "\\" else 1
                    text += code[j+size-1]
                    j += size
            found.append((code[max(0, i-3):i], text))
            i = j + 1
        elif inside and c == "}" and not depth:
            return found, i + 1
        else:
            depth += (c == "{") - (c == "}")
            i += 1
    return found, i


class LanguageTests(unittest.TestCase):
    def test_everything_is_translated(self):
        root = Path(monitor.__file__).parent
        source = (root / "english.js").read_text(encoding="utf-8")
        pairs = json.loads(source[source.index("= {") + 2:source.rindex(";")], object_pairs_hook=list)
        english = dict(pairs)
        self.assertEqual(len(pairs), len(english), "repeated keys")
        russian = re.compile("[А-Яа-яЁё]").search
        used = set()
        class Page(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if ("translate", "no") not in attrs:
                    used.update(value for _, value in attrs if value and russian(value))
            def handle_data(self, data):
                if russian(data):
                    used.add(" ".join(data.split()))
        Page().feed((root / "index.html").read_text(encoding="utf-8"))
        for path in root.glob("*.js"):
            if path.name == "english.js":
                continue
            code = path.read_text(encoding="utf-8")
            # A variable with this name would hide the function: tr() then fails in the browser.
            self.assertEqual(re.findall(r"""^.*(?<!["'])\btr\b(?![(`"']).*$""", re.sub("//.*|function tr", "", code), re.M), [], path.name)
            for prefix, text in literals(code)[0]:
                if russian(text):
                    self.assertTrue(prefix.endswith(("tr", "tr(")), f"{path.name}: {text} is not in tr()")
                    used.add(text)
        self.assertEqual(sorted(used - english.keys()), [], "without a translation")
        self.assertEqual(sorted(english.keys() - used), [], "not used any more")
        for key, text in english.items():
            self.assertFalse(russian(text), key)
            self.assertEqual(key.count("{}"), text.count("{}"), key)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for obj, name, path in [(monitor, "PLAYERS", self.root), (monitor, "XDP", self.root),
                                (monitor, "CONTROL", self.root / "control"),
                                (geography, "DENIED", self.root / "denied"),
                                (geography, "RULES", self.root / "geoblock.conf")]:
            change = patch.object(obj, name, path)
            change.start()
            self.addCleanup(change.stop)
        # The load of the test machine must not add CPU events.
        counters = patch.object(health, "counters", return_value={})
        counters.start()
        self.addCleanup(counters.stop)
        self.archive = self.root / "events.json"
        self.detector = monitor.Detector(20, 20000, self.archive)
        self.panel = monitor.Monitor("eth0", self.detector)
        self.panel.path = self.root / "test.db"

    def tearDown(self):
        for store in (self.panel.health, self.panel.minutes):
            if store:
                store.db.close()

    def test_plugin_snapshot(self):
        class Plugin:
            def add_hook(self, event, callback):
                self.event = event
                self.callback = callback

        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "monitoring.py"
        spec = importlib.util.spec_from_file_location("monitoring", path)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, minqlx=SimpleNamespace(Plugin=Plugin)):
            spec.loader.exec_module(mod)
        mod.DIRECTORY = self.root
        with patch.dict(os.environ, MONITORING="0"):
            self.assertFalse(hasattr(mod.monitoring(), "event"))
        mod.network = lambda: (100, 200)
        with patch.dict(os.environ, NET_PORT="27960", MONITORING="1"):
            plugin = mod.monitoring()
        plugin.players = lambda: [SimpleNamespace(steam_id=90000000001), SimpleNamespace(
            steam_id=76561198000000001, ip="192.0.2.1", clean_name="<test>", team="free", ping=30)]
        plugin.get_cvar = lambda key: "campgrounds"
        plugin.game = SimpleNamespace(state="in_progress")
        self.assertEqual(plugin.event, "frame")
        plugin.callback()
        data = self.panel.collect(time.time())["servers"][0]
        self.assertEqual(data["bots"], 1)
        self.assertEqual(data["players"][0]["steam"], "76561198000000001")
        self.assertEqual(data["players"][0]["name"], "<test>")
        self.assertEqual(data["rx"], 100)
        # The scores after a match are not the match any more.
        def match():
            plugin.next_sample = 0
            plugin.sample()
            return json.loads((self.root / "27960.json").read_text())["match"]
        self.assertTrue(match())
        plugin.finish({})
        self.assertFalse(match())
        plugin.begin("campgrounds", "ffa")
        self.assertTrue(match())
        plugin.game.state = "warmup"
        self.assertFalse(match())
        plugin.game = None
        self.assertFalse(match())

    def test_attack_in_the_game_chat(self):
        class Plugin:
            def add_hook(self, event, callback):
                pass
        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "monitoring.py"
        spec = importlib.util.spec_from_file_location("monitoring", path)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, minqlx=SimpleNamespace(Plugin=Plugin)):
            spec.loader.exec_module(mod)
        mod.DIRECTORY = self.root
        with patch.dict(os.environ, NET_PORT="27960", MONITORING="1"):
            plugin = mod.monitoring()
        chat = []
        def person(name, steam, state="active"):
            return SimpleNamespace(steam_id=steam, connection_state=state, tell=lambda text: chat.append((name, text)))
        first, second = person("first", 76561198000000001), person("second", 76561198000000002, "primed")
        plugin.msg = lambda text: chat.append(("all", text))
        clock = [0]
        def step(t, players, tick=None):
            """What the chat gets in this second."""
            clock[0] = t
            if tick:
                self.detector.add(dict(sample(t), **tick))
            self.panel.notice.check(t, self.detector)
            with patch.object(mod.time, "time", lambda: t):
                plugin.attack_notice(players)
            said = chat[:]
            chat.clear()
            return said
        flood = dict(drop=[600, 60000])
        quiet = dict(drop=[0, 0])
        started, ended = mod.ATTACK_STARTED, mod.ATTACK_ENDED
        # A download is large too, but it is not dropped.
        for t in range(1000, 1010):
            self.assertEqual(step(t, [first], {"pass": [90, 9000], "drop": [1, 100]}), [])
        for t in range(1010, 1030):
            step(t, [first], quiet)
        self.assertFalse((self.root / "attack.state").exists())
        self.assertEqual([step(t, [first], flood) for t in (1100, 1101)], [[], []])
        self.assertEqual(step(1102, [first, second], flood), [("first", started)])
        self.assertEqual(step(1103, [first, second], flood), [])
        # Told as soon as the game is loaded, and once.
        second.connection_state = "active"
        self.assertEqual(step(1104, [first, second], flood), [("second", started)])
        for t in range(1105, 1165):
            self.assertEqual(step(t, [first, second], quiet), [])
        # The next wave is the same attack.
        for t in range(1165, 1170):
            self.assertEqual(step(t, [first, second], flood), [])
        for t in range(1170, 1289):
            self.assertEqual(step(t, [first, second], quiet), [])
        self.assertEqual(step(1289, [first, second], quiet), [("all", ended)])
        self.assertEqual(step(1290, [first, second], quiet), [])
        # Nobody there who was told, nobody to thank.
        for t in range(1400, 1405):
            step(t, [], flood)
        # Those who come in the quiet minutes after it are not told about an attack.
        for t in range(1405, 1530):
            self.assertEqual(step(t, [first] if t > 1450 else [], quiet), [])
        # The data of the filter are lost: the end was not seen.
        self.detector.finish()
        self.panel.notice.attack = None
        for t in range(2000, 2005):
            step(t, [first], flood)
        self.detector.finish(interrupted=True)
        for t in range(2005, 2200):
            self.assertEqual(step(t, [first]), [])
        self.assertIsNone(plugin.told)
        # The panel stops during an attack.
        for t in range(3000, 3005):
            step(t, [first], flood)
        self.assertIsNotNone(plugin.told)
        self.panel.notice.check = lambda now, detector: None
        self.assertEqual(step(3040, [first]), [])
        self.assertIsNone(plugin.told)

    def test_password_survives_restart_and_honors_existing_config(self):
        config = self.root / "manual"
        config.mkdir()
        secret, written = bootstrap.password(self.root, config)
        self.assertAlmostEqual(written, time.time(), delta=60)
        self.assertGreaterEqual(len(secret), 32)
        if os.name == "posix":
            self.assertEqual((self.root / "password").stat().st_mode & 0o777, 0o600)
        self.assertEqual(bootstrap.password(self.root, config)[0], secret)
        (config / "password").write_bytes(b"existing-secret-credential\n")
        self.assertEqual(bootstrap.password(self.root, config)[0], b"existing-secret-credential")

    def test_auto_interface(self):
        panel = monitor.Monitor("auto", self.detector)
        now = time.time()
        def publish(name, stamp):
            (self.root / (name + ".json")).write_text(json.dumps(sample(stamp)))
        (self.root / "incomplete.json").write_text('{"version":1}')
        publish("eth0", now-30)
        publish("ens3", now)
        self.assertEqual(panel.collect(now)["iface"], "ens3")
        publish("eth0", now+1)
        self.assertIsNone(panel.collect(now+1)["xdp"])
        publish("eth0", now+7)
        self.assertEqual(panel.collect(now+7)["iface"], "eth0")
        self.assertEqual(len(panel.history), 1)
        panel.health.db.close()
        panel.minutes.db.close()

    def test_monthly_geo_refresh(self):
        now = datetime(2026, 1, 5)
        refresh = bootstrap.refresh_city
        updates = self.panel.geo_updates
        with patch.object(bootstrap, "download_city", side_effect=[OSError(), "reader"]) as fetch:
            with self.assertLogs(level="WARNING"):
                name = refresh(self.root, None, now, updates)
            self.assertEqual(name, "city-2025-12.mmdb")
            self.assertEqual(updates.get_nowait(), "reader")
            self.assertEqual(fetch.call_count, 2)
        with patch.object(bootstrap, "download_city", return_value="new") as fetch:
            name = refresh(self.root, name, now, updates)
            self.assertEqual(name, "city-2026-01.mmdb")
            self.assertEqual(refresh(self.root, name, now, updates), name)
            fetch.assert_called_once()
        self.assertFalse(self.panel.geo)
        self.assertTrue(self.panel.collect(time.time())["geo"])

    def test_broken_geo_download_preserves_previous_file(self):
        old = self.root / "city-2025-12.mmdb"
        old.write_bytes(b"old")
        response = io.BytesIO(gzip.compress(b"broken"))
        response.headers = {}
        with patch.object(bootstrap, "build_opener", lambda *args: SimpleNamespace(open=lambda *a, **k: response)), \
             patch.object(bootstrap, "open_city", side_effect=ValueError()):
            with self.assertRaises(ValueError):
                bootstrap.download_city(self.root, "2026-01")
        self.assertEqual(list(self.root.iterdir()), [old])

    def test_geo_download_is_slow_and_resumes(self):
        content = os.urandom(50000)
        clock, sleeps, requests = [100.0], [], []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        class Response(io.BytesIO):
            status, headers = 200, {"Content-Length": "50000", "ETag": '"1"'}
        def fetch(request, timeout):
            requests.append(request.headers)
            start = int(request.headers.get("Range", "bytes=0-")[6:-1])
            # Every connection breaks after 20000 bytes.
            response = Response(content[start:start+20000])
            response.status = 206 if start else 200
            return response
        fake = SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0])
        def load(rate, open=fetch):
            result = b""
            with patch.object(bootstrap, "time", fake), \
                 patch.object(bootstrap, "build_opener", lambda *args: SimpleNamespace(open=open)), \
                 bootstrap.Download("https://example.com/", lambda: rate) as download:
                while chunk := download.read(131072):
                    result += chunk
            return result
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(load(10000), content)
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([(r.get("Range"), r.get("If-range")) for r in requests],
                         [(None, None), ("bytes=20000-", '"1"'), ("bytes=40000-", '"1"')])
        # Five seconds for the bytes and two waits of a minute.
        self.assertAlmostEqual(clock[0], 225, places=3)
        self.assertLess(max(s for s in sleeps if s != 60), .5)
        # A missing release is reported at once, a lasting failure in the end.
        def missing(request, timeout):
            raise HTTPError("https://example.com/", 404, "", {}, None)
        del sleeps[:]
        with self.assertRaises(HTTPError):
            load(None, missing)
        self.assertEqual(sleeps, [])
        def banned(request, timeout):
            if "Range" in request.headers:
                raise TimeoutError()
            return fetch(request, timeout)
        with self.assertRaises(TimeoutError), self.assertLogs(level="WARNING"):
            load(None, banned)
        self.assertEqual(sleeps, [60, 120, 240, 480, 960, 1920])

    def test_download_rate_follows_the_filter(self):
        self.assertIsNone(monitor.download_rate())
        path = self.root / "eth0.json"
        for settings, rate in ((None, 15625), (dict(smart_ban_min_mbps=3, smart_ban_min_pps=0), 187500),
                               (dict(smart_ban_min_mbps=0, smart_ban_min_pps=200), 100000),
                               (dict(smart_ban_min_mbps=900, smart_ban_min_pps=0), 1000000)):
            path.write_text(json.dumps(dict(sample(1), settings=settings)))
            self.assertEqual(monitor.download_rate(), rate)
        path.write_text("{")
        self.assertEqual(monitor.download_rate(), 15625)

    def test_disconnect_hook(self):
        class Plugin:
            def add_hook(self, event, callback):
                if event == "player_disconnect":
                    self.on_drop = callback

        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "monitoring.py"
        spec = importlib.util.spec_from_file_location("monitoring", path)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, minqlx=SimpleNamespace(Plugin=Plugin)):
            spec.loader.exec_module(mod)
        mod.DIRECTORY = self.root
        mod.network = lambda: (0, 0)
        with patch.dict(os.environ, NET_PORT="27960", MONITORING="1"):
            plugin = mod.monitoring()
        plugin.players = lambda: []
        plugin.get_cvar = lambda key: "campgrounds"
        plugin.game = SimpleNamespace(state="in_progress")
        plugin.on_drop(SimpleNamespace(steam_id=90000000001), "timed out")
        player = SimpleNamespace(steam_id=76561198000000001, clean_name="<test>")
        for reason in ("timed out", "kicked: private text", "disconnected", None):
            plugin.on_drop(player, reason)
        plugin.sample()
        now = time.time()
        self.panel.status = self.panel.collect(now)
        self.assertNotIn("disconnects", self.panel.status["servers"][0])
        self.assertIsNotNone(self.panel.status["servers"][0]["process_cpu"])
        self.panel.collect(now + 1)
        self.panel.collect(now + 12)
        self.panel.collect(now + 13)
        self.panel.health.db.close()
        self.panel.health = None
        self.panel.collect(now)
        # The server was empty: its restart is not an event.
        result = health.timeline(self.panel.health_path, now+14, 24, "all", 0)
        self.assertEqual(result["counts"]["disconnects"], 4)
        self.assertEqual(result["counts"]["timeouts"], 1)
        self.assertFalse([r for r in result["rows"] if r["kind"] == "gap"])
        self.assertNotIn("private text", str(result))
        self.assertNotIn(str(player.steam_id), str(result))
        self.assertEqual({r["reason"] for r in result["rows"]},
                         {"kick", "timeout", "quit", "unknown"})

    def test_gap_only_with_players(self):
        t = 10000000
        h = health.Health(self.panel.health_path)
        self.addCleanup(h.db.close)
        with patch.object(health, "counters", return_value={}):
            for port, players in ((27960, []), (27961, [{}, {}])):
                h.update(t, [dict(port=port, time=t, players=players, online=True)])
                for delta in (11, 12):
                    h.update(t+delta, [dict(port=port, online=False)])
        rows = health.timeline(self.panel.health_path, t+12, 1, "gap", 0)["rows"]
        self.assertEqual([(r["port"], r["players"]) for r in rows], [(27961, 2)])

    def test_memory(self):
        path = self.root / "meminfo"
        self.assertIsNone(health.memory(path))
        path.write_text("MemTotal: 2000 kB\nMemFree: 70 kB\nMemAvailable: 1200 kB\n"
                        "HugePages_Total: 0\nSwapTotal: 100 kB\nSwapFree: 40 kB\n")
        self.assertEqual(health.memory(path), dict(ram=[800*1024, 2000*1024], swap=[60*1024, 100*1024]))

    def test_bans_are_named_and_removed(self):
        t = time.time()
        ban = dict(since=t, reason="smart-global", mbps=2, pps=3258, until=t+3000)
        def publish(offset, *banned, unban=True, players=(), **extra):
            (self.root / "eth0.json").write_text(json.dumps(dict(
                sample(t+offset), bans=len(banned), unban=unban, banned=[dict(ban, ip=ip) for ip in banned], **extra)))
            (self.root / "27960.json").write_text(json.dumps(dict(
                time=t+offset, rx=0, tx=0, players=[dict(steam="7656119800000000"+ip[-1], name="Nick"+ip[-1], ip=ip,
                                                         team="free", ping=9) for ip in players])))
            self.panel.status = self.panel.collect(t+offset)
            return {b["ip"]: b["players"] for b in self.panel.status["xdp"]["banned"]}
        publish(0, players=["192.0.2.1", "192.0.2.2"])
        # Addresses nobody played from are only counted.
        self.assertEqual(publish(5, "192.0.2.1", "192.0.2.9"), {"192.0.2.1": ["Nick1"]})
        self.assertEqual(self.panel.status["xdp"]["origins"]["total"], 2)
        # A player whose ban is too old for the details of the filter.
        self.assertEqual(publish(6, "192.0.2.9", banned_ips=["192.0.2.9", "192.0.2.2"]), {"192.0.2.2": ["Nick2"]})
        self.assertNotIn("until", self.panel.status["xdp"]["banned"][0])
        # Kept while the ban lasts, forgotten an hour after the last visit otherwise.
        self.assertEqual(publish(4000, "192.0.2.1"), {"192.0.2.1": ["Nick1"]})
        self.assertEqual(list(self.panel.addresses), ["192.0.2.1"])

        app = monitor.application(self.panel, b"example-password")
        sent, statuses = [], []
        class Socket:
            __enter__ = lambda s: s
            __exit__ = settimeout = lambda *args: None
            sendto = lambda s, data, path: sent.append((data, Path(path).name))
        def post(ip="192.0.2.1", **extra):
            env = dict(PATH_INFO="/unban", QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL="unban",
                       CONTENT_LENGTH=str(len(ip)), HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(ip.encode())
            app({**env, **extra}, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        fake = SimpleNamespace(socket=lambda *args: Socket(), AF_UNIX=1, SOCK_DGRAM=2)
        with patch.object(monitor, "socket", fake), patch.object(monitor.time, "time", lambda: t+4000):
            for refused in (dict(HTTP_AUTHORIZATION=""), dict(REQUEST_METHOD="GET"), dict(HTTP_X_PANEL=""),
                            dict(HTTP_SEC_FETCH_SITE="cross-site"), dict(ip="192.0.2.9"), dict(ip="x"*500),
                            dict(CONTENT_LENGTH="-5")):
                self.assertIn(post(**refused), ("401", "403", "404"), refused)
            self.assertEqual(sent, [])
            self.assertEqual(post(), "204")
            self.assertEqual(sent, [(b"unban 192.0.2.1", "eth0.sock")])
            with patch.object(Socket, "sendto", side_effect=OSError), self.assertLogs(level="ERROR"):
                self.assertEqual(post(), "502")
        def journal(kind):
            return [(r["kind"], r["name"]) for r in
                    health.timeline(self.panel.health_path, t+4003, 1, kind, 0)["rows"]]
        publish(4001, "192.0.2.1")
        self.assertEqual(journal("unban"), [])
        publish(4002)
        publish(4003)
        self.assertEqual(journal("unban"), [("unban", "Nick1")])
        self.assertNotIn(("unban", "Nick1"), journal("problems"))
        for file in self.root.glob("health.db*"):
            self.assertNotIn(b"192.0.2.", file.read_bytes())
        publish(4004, "192.0.2.1", unban=False)
        self.assertEqual(post(), "404")

        # All at once, also with addresses nobody played from.
        sent.clear()
        with patch.object(monitor, "socket", fake):
            publish(4005, "192.0.2.9")
            self.assertEqual(post("all"), "404", "an older filter")
            publish(4006, "192.0.2.9", unban=False, cleared=None)
            self.assertEqual(post("all"), "404")
            publish(4007, "192.0.2.9", cleared=None)
            self.assertEqual((post("all", HTTP_X_PANEL=""), sent), ("403", []))
            self.assertEqual((post("all"), sent), ("204", [(b"unban all", "eth0.sock")]))
        def cleared():
            return [r["reason"] for r in health.timeline(self.panel.health_path, t+4200, 1, "unban", 0)["rows"]]
        self.assertEqual(cleared(), [None])
        # Repeated in every snapshot, recorded once.
        for offset in (4008, 4009):
            publish(offset, cleared=[t+4008, 345])
        self.assertEqual(cleared(), ["345", None])
        # Nothing was lifted, or it was long ago.
        publish(4010, cleared=[t+4010, 0])
        publish(4100, cleared=[t+4011, 7])
        self.assertEqual(cleared(), ["345", None])

    def test_origins_of_bans(self):
        t = time.time()
        places = {"1": ("BR", "Belém"), "2": ("BR", "Belém"), "3": ("IN", "")}
        def publish(offset, *ips, **extra):
            (self.root / "eth0.json").write_text(json.dumps(dict(
                sample(t+offset), bans=len(ips), banned=[dict(ip=ip) for ip in ips[:1]], **extra)))
            self.panel.status = self.panel.collect(t+offset)
            return self.panel.status["xdp"]["origins"]
        first, second, third = ("192.0.2." + n for n in places)
        with patch.object(monitor, "locate", lambda geo, ip: (*places[ip[-1]], None, None)):
            # Bans given before the panel started do not belong to the attack.
            result = publish(0, first, banned_ips=[first])
            self.assertEqual((result["total"], result["countries"]), (1, [("BR", 1)]))
            self.assertNotIn("countries", self.panel.detector.current)
            result = publish(1, third, second, first, banned_ips=[third, second, first])
            self.assertEqual(result, dict(total=3, countries=[("BR", 2), ("IN", 1)], country_count=2,
                                          cities=[("BR", "Belém", 2), ("IN", "", 1)], city_count=2))
            self.assertEqual(self.panel.detector.current["countries"], {"IN": 1, "BR": 1})
            self.assertEqual((sorted(self.panel.detector.current["cities"]), self.panel.detector.current["city_count"]),
                             ([("BR", "Belém", 1), ("IN", "", 1)], 2))
            self.assertNotIn("cities", self.panel.status["alert"])
            self.assertNotIn("banned_ips", self.panel.status["xdp"])
            # The same bans are counted once.
            publish(2, third, second, first, banned_ips=[third, second, first])
            self.assertEqual(self.panel.detector.current["countries"], {"IN": 1, "BR": 1})
            # An older filter names only the latest of them.
            self.assertEqual(publish(3, third, second, first)["total"], 1)
            self.assertEqual(publish(4)["total"], 0)
        self.panel.detector.finish()
        self.assertEqual(json.loads(self.archive.read_text())[0]["countries"], {"IN": 1, "BR": 1})
        self.assertNotIn("192.0.2.", self.archive.read_text())

    def test_filter_settings(self):
        t = time.time()
        settings = dict(global_mbps_limit=3, ban_seconds=3000, smart_global_enabled=True)
        def publish(offset, config=True, paused=None, **changes):
            settings.update(changes)
            (self.root / "eth0.json").write_text(json.dumps(dict(
                sample(t+offset), config=config, settings=settings, paused_until=paused,
                limits=dict(global_mbps_limit=[.5, 10000], ban_seconds=[10, 604800]))))
            self.panel.status = self.panel.collect(t+offset)
        def journal(kind="filter"):
            return [json.loads(r["reason"]) for r in
                    health.timeline(self.panel.health_path, t+60, 1, kind, 0)["rows"]]
        publish(0)
        app = monitor.application(self.panel, b"example-password")
        sent, statuses = [], []
        def post(body, **extra):
            env = dict(PATH_INFO="/filter", QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL="filter",
                       CONTENT_LENGTH=str(len(body)), HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body.encode())
            app({**env, **extra}, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        with patch.object(self.panel, "ask_filter", sent.append):
            good = '{"global_mbps_limit": 5.5, "ban_seconds": 600}'
            for refused in (dict(HTTP_AUTHORIZATION=""), dict(REQUEST_METHOD="GET"), dict(HTTP_X_PANEL="unban"),
                            dict(HTTP_SEC_FETCH_SITE="cross-site")):
                self.assertIn(post(good, **refused), ("401", "403"), refused)
            for body in ("", "{", "[]", "{}", "5", "["*500, '{"whitelist": 1}', '{"smart_global_enabled": 0}',
                         '{"ban_seconds": "60"}', '{"ban_seconds": true}', '{"ban_seconds": NaN}',
                         '{"pause": 1.5}', '{"pause": 60, "ban_seconds": 60}', " "*600 + good):
                self.assertEqual(post(body), "400", body)
            self.assertEqual(sent, [])
            self.assertEqual((post(good), post('{"pause": 900}')), ("204", "204"))
            self.assertEqual(sent, ["set " + good, "pause 900"])
            publish(1, config=False)
            self.assertEqual(post(good), "404")
        self.assertEqual(journal(), [])
        # Changes are recorded when the filter confirms them, also those made on the host.
        publish(2, global_mbps_limit=5.5, paused=t+900)
        publish(3, paused=t+900)
        publish(4)
        self.assertEqual(journal(), [{"paused_until": [t+900, None]},
                                     {"global_mbps_limit": [3, 5.5], "paused_until": [None, t+900]}])
        self.assertEqual(journal("problems"), [])
        # An older filter without settings changes nothing.
        (self.root / "eth0.json").write_text(json.dumps(sample(t+5)))
        self.panel.status = self.panel.collect(t+5)
        with patch.object(self.panel, "ask_filter", sent.append):
            self.assertEqual(post(good), "404")
        self.assertEqual(len(journal()), 2)

    def test_server_control(self):
        t = time.time()
        folder = self.root / "control"
        folder.mkdir()
        messages = []
        self.panel.alerts = notify.Alerts(messages.append)
        def publish(offset, state="running", busy=None, log=(), players=2, game=None, service=True, **more):
            """`game` is the time of the last snapshot of the game, now by default."""
            game = offset if game is None else game
            (self.root / "27960.json").write_text(json.dumps(dict(
                time=t+game, rx=0, tx=0, players=[dict(steam=f"7656119800000000{i}", name=f"Nick{i}", ip=f"192.0.2.{i}",
                                                       team="free", ping=9) for i in range(players)])))
            if service:
                (folder / "servers.json").write_text(json.dumps(dict(
                    time=t+offset, states={"27960": state, "27961": "missing"}, busy={"27960": busy} if busy else {}, **more,
                    log=[dict(id=i, time=t+at, end=t+at+1, port=27960, action=action, error=error)
                         for i, (at, action, error) in enumerate(log)])))
            self.panel.status = self.panel.collect(t+offset)
            return self.panel.status["servers"][0]
        def journal(kind):
            return [(r["kind"], r["reason"] and json.loads(r["reason"])) for r in
                    health.timeline(self.panel.health_path, t+900, 1, kind, 0)["rows"]]

        self.assertIsNone(publish(0, service=False)["control"])
        app = monitor.application(self.panel, b"example-password")
        sent, statuses = [], []
        def post(body, **extra):
            env = dict(PATH_INFO="/server", QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL="server",
                       CONTENT_LENGTH=str(len(body.encode())), HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body.encode())
            app({**env, **extra}, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        with patch.object(monitor, "send", lambda path, text: sent.append((path.name, text))), \
             patch.object(monitor.time, "time", lambda: t+3):
            self.assertEqual(post("stop 27960"), "404")
            server = publish(3)
            self.assertEqual((server["online"], server["control"]["state"], server["control"]["expected"]),
                             (True, "running", False))
            for refused in (dict(HTTP_AUTHORIZATION=""), dict(REQUEST_METHOD="GET"), dict(HTTP_X_PANEL="filter"),
                            dict(HTTP_SEC_FETCH_SITE="cross-site")):
                self.assertIn(post("stop 27960", **refused), ("401", "403"), refused)
            for body in ("", "stop", "stop 6379", "kill 27960", "stop 27960 27961", "stop 27960\n",
                         "start 27961 27960", "create", "create ", "create []", "create {", "create 27961 {}", "delete", "delete 27961 {}",
                         'create {"name":"' + "a" * 9000 + '"}', "settings {}", "settings 27960", "settings 27960 []"):
                self.assertEqual(post(body), "400", body[:80])
            self.assertEqual(sent, [])
            self.assertEqual((post("stop 27960"), post("start 27961")), ("204", "204"))
            self.assertEqual(sent, [("control.sock", "stop 27960"), ("control.sock", "start 27961")])
            # The form of a new server goes to a service that has offered one.
            form = 'create {"mode":"ffa","name":"\u2605 Instagib","rcon":"example-secret"}'
            self.assertEqual(post(form), "404")
            # An older service does not know the new servers and tells nothing about the settings.
            self.assertEqual((post("start 27965"), post("start 27966")), ("404", "404"))
            servers = {s["port"]: s["control"] for s in self.panel.status["servers"]}
            self.assertEqual((servers[27965], servers[27961]["settings"]), (None, None))
            made = [dict(port=27960, title="FFA", mode="ffa", deletable=False), dict(port=27966, title="Night FFA", mode="ffa", deletable=True)]
            offer = dict(modes=[dict(id="ffa", title="FFA", slots=24)], sources={})
            publish(3, servers=made, new=offer, created=None)
            self.assertEqual([(s["port"], s["name"]) for s in self.panel.status["servers"]], [(27960, "FFA"), (27966, "Night FFA")])
            self.assertEqual(self.panel.status["new"], dict(offer, created=None, saved=None, loading=None, loaded=None))
            self.assertEqual((post(form), sent.pop()), ("204", ("control.sock", form)))
            self.assertEqual((post("delete 27960"), post("start 27961")), ("404", "404"))
            self.assertEqual(post("delete 27966"), "404")    # The service has not told its state.
            data = json.loads((folder / "servers.json").read_text())
            data["states"]["27966"] = "exited"
            (folder / "servers.json").write_text(json.dumps(data))
            self.assertEqual((post("delete 27966"), sent.pop()), ("204", ("control.sock", "delete 27966")))
            # The settings of a server that exists, with the time on its maps.
            change = 'settings 27960 {"name":"FFA","maps":["campgrounds"],"rcon":"example-secret"}'
            self.assertEqual(post(change), "404")
            values = dict(name="FFA \u2605", maps=["campgrounds"], start="campgrounds")
            publish(3, servers=made, new=offer, created=None, saved=dict(request="abc", port=27960, error=None), changed=[27960],
                    current={"27960": values}, maps=dict(ffa=dict(campgrounds=True, theedge=False)))
            row = self.panel.status["servers"]
            self.assertEqual([(s["control"]["editable"], s["control"]["changed"]) for s in row if s["control"]], [(True, True)])
            self.assertEqual(self.panel.status["new"]["saved"]["request"], "abc")
            # Not sent to every open page every second.
            self.assertNotIn("theedge", json.dumps(self.panel.status))
            self.assertEqual((post(change), sent.pop()), ("204", ("control.sock", change)))
            self.assertEqual(post(change.replace("27960", "27966")), "404")
            item = 'workshop 27960 {"request":"abc","add":"1631154768"}'
            self.assertEqual((post(item), sent.pop(), post("workshop {}")), ("204", ("control.sock", item), "400"))
            def ask(query):
                env = dict(PATH_INFO="/settings", QUERY_STRING=query, REQUEST_METHOD="GET",
                           HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode())
                body = app(env, lambda status, headers: statuses.append(status[:3]))[0]
                return statuses[-1], body and json.loads(body)
            self.assertEqual(ask("27960"), ("200", dict(values, known=dict(ffa=dict(campgrounds=True, theedge=False)), played={})))
            self.assertEqual((ask("27966")[0], ask("")[0], ask("2796")[0]), ("404", "400", "400"))
            # The list outlives the service and a restart of the panel, the names outlive the servers.
            publish(3, servers=made[1:], new=offer, created=None)
            (folder / "servers.json").unlink()
            again = monitor.Monitor("eth0", monitor.Detector(20, 20000, self.root / "events.json"))
            self.assertEqual((again.listed, again.names[27960], again.names[27966]), ({27966: "Night FFA"}, "FFA", "Night FFA"))
            # A game that reports is shown even if nobody has told about it.
            rows = again.servers(t+3, {})
            self.assertEqual([(s["port"], s["name"], s["online"]) for s in rows], [(27960, "FFA", True), (27966, "Night FFA", False)])
            again.roster_path.write_text("[1]")
            self.assertEqual(monitor.Monitor("eth0", monitor.Detector(20, 20000, self.root / "events.json")).listed, monitor.SERVERS)
            self.panel.enlist(monitor.SERVERS)
            publish(3, busy=["stop", t+3])
            self.assertEqual(post("restart 27960"), "404")

        # Stopped with people on it: offline at once, neither a failure nor an alert.
        stop = (3, "stop", None)
        server = publish(5, "exited", log=[stop], game=3)
        self.assertEqual((server["online"], server["control"]["stopped"], server["left"]), (False, True, 2))
        publish(400, "exited", log=[stop], game=3)
        self.assertEqual((journal("gap"), messages), ([], []))
        # Started, then restarted with people on it.
        log = [stop, (400, "start", None)]
        self.assertTrue(publish(403, log=log, game=3)["control"]["expected"])
        self.assertTrue(publish(430, log=log)["online"])
        log.append((440, "restart", None))
        # The snapshot of the previous process is fresh, but says nothing about the new one.
        self.assertFalse(publish(442, log=log, game=439)["online"])
        self.assertTrue(publish(455, log=log, game=439)["control"]["expected"])
        self.assertEqual((journal("gap"), messages), ([], []))
        # It never came back, that is a failure.
        publish(600, log=log, game=439)
        self.assertEqual(len(messages), 1)
        self.assertIn("не отвечает", messages[0])
        log.append((610, "start", "port is already allocated"))
        publish(612, log=log, game=439)
        self.assertEqual(journal("server"), [("server", [action, error]) for _, action, error in reversed(log)])
        self.assertEqual(journal("problems"), [])
        # A silent server without any request is still a failure.
        publish(700, log=log)
        publish(712, log=log, game=700)
        self.assertEqual(journal("gap"), [("gap", None)])

    def test_geoblock(self):
        t = time.time()
        folder = self.root / "control"
        folder.mkdir()
        geography.Geography(self.panel.path).db.close()
        self.panel.available = True
        geography.RULES.write_text('GEOBLOCK_COUNTRIES="de"\nGEOBLOCK_SAMPLE=1')
        whole = dict(on=True, countries=["lv", "ru"], default=["de"], sample=False, busy=None, answer=None, allow="192.0.2.7 # me", missing=[], updated=t)
        def publish(**more):
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={"27960": "running"}, busy={}, **more,
                log=[dict(id=1, time=t-9, end=t, port=None, action="geo-on", error=None)])))
            self.panel.status = self.panel.collect(t)
        app = monitor.application(self.panel, b"example-password")
        statuses, sent = [], []
        def ask(path, body=None):
            env = dict(PATH_INFO=path, QUERY_STRING="", REQUEST_METHOD="GET" if body is None else "POST", HTTP_X_PANEL=path[1:],
                       CONTENT_LENGTH=str(len((body or "").encode())), HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO((body or "").encode())
            answer = app(env, lambda status, headers: statuses.append(status[:3]))[0]
            return statuses[-1], answer
        def rules():
            report = json.loads(self.panel.report("30"))
            return report["allowed"], report["sampling"]
        with patch.object(monitor, "send", lambda path, text: sent.append(text)):
            # An older service or none: only what geoblock.conf says.
            publish()
            self.assertIsNone(self.panel.status["geoblock"])
            self.assertEqual((ask("/geoblock")[0], ask("/server", 'geoblock {"on":true}')[0]), ("404", "404"))
            self.assertEqual(rules(), (["DE"], False))
            publish(geoblock=whole)
            self.assertEqual(self.panel.status["geoblock"], dict(on=True, busy=None, answer=None, missing=[], count=2))
            self.assertEqual(json.loads(ask("/geoblock")[1]), whole)
            # At once, the kept report is not used.
            self.assertEqual(rules(), (["LV", "RU"], None))
            publish(geoblock=dict(whole, on=False, sample=True))
            self.assertEqual(rules(), (None, None))
            self.assertEqual([ask("/server", body)[0] for body in ('geoblock {"on":true}', "geoblock", "geoblock []", "geoblock 27960 {}")], ["204", "400", "400", "400"])
        self.assertEqual(sent, ['geoblock {"on":true}'])
        rows = health.timeline(self.panel.health_path, t+1, 1, "server", 0)["rows"]
        self.assertEqual([(row["port"], json.loads(row["reason"])) for row in rows], [(None, ["geo-on", None])])

    def test_upkeep(self):
        t = time.time()
        folder, copies = self.root / "control", self.root / "backups"
        folder.mkdir()
        copies.mkdir()
        name = "qlds-20261231-120000.tar.gz"
        (copies / name).write_bytes(b"passwords")
        (copies / "update.json").write_text("{}")
        whole = dict(present=dict(commit="a" * 40, time=1), available=True, count=2, changes=["One", "Two"], busy=None, answer=None, last=None,
                     backups=[dict(name=name, size=9, time=t)])
        app = monitor.application(self.panel, b"example-password")
        statuses, sent = [], []
        def ask(path, body=None, query="", **more):
            env = dict(PATH_INFO=path, QUERY_STRING=query, REQUEST_METHOD="GET" if body is None else "POST", HTTP_X_PANEL=path[1:],
                       CONTENT_LENGTH=str(len(body or "")), HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode(), **more)
            env["wsgi.input"] = io.BytesIO((body or "").encode())
            answer = app(env, lambda status, headers: statuses.append((status[:3], dict(headers))))
            data = b"".join(answer)
            if hasattr(answer, "close"):
                answer.close()
            return statuses[-1][0], data
        with patch.object(monitor, "send", lambda path, text: sent.append(text)), patch.object(monitor, "BACKUPS", copies):
            # An older service or none.
            self.assertEqual((ask("/upkeep")[0], ask("/server", 'upkeep {"backup":true}')[0]), ("404", "404"))
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={}, busy={}, log=[], upkeep=whole)))
            self.panel.status = self.panel.collect(t)
            self.assertEqual(self.panel.status["upkeep"], dict(count=2, busy=None, answer=None, last=None))
            self.assertEqual(json.loads(ask("/upkeep")[1]), whole)
            self.assertEqual([ask("/server", body)[0] for body in ('upkeep {"backup":true}', "upkeep", "upkeep []")], ["204", "400", "400"])
            self.assertEqual(ask("/backup", query=name), ("200", b"passwords"))
            self.assertEqual(statuses[-1][1]["Content-Length"], "9")
            self.assertIn(name, statuses[-1][1]["Content-Disposition"])
            for query in ("", "update.json", "../control/servers.json", name + "/", name + "\n", "qlds-20261231-120000.tar.gz.tmp"):
                self.assertEqual(ask("/backup", query=query)[0], "400", query)
            self.assertEqual(ask("/backup", query=name.replace("12", "11"))[0], "404")
            self.assertEqual(ask("/backup", query=name, HTTP_SEC_FETCH_SITE="cross-site")[0], "400")
        self.assertEqual(sent, ['upkeep {"backup":true}'])
        # A page of an older version notices the new one.
        self.assertRegex(json.loads(ask("/api", query="live")[1])["build"], "^[0-9a-f]{12}$")
        compose = (monitor.ROOT / "compose.1.yml").read_text(encoding="utf-8")
        self.assertIn("./backups:/backups:ro", compose)
        self.assertIn(f'NAME = re.compile(r"{monitor.BACKUP.pattern}")', (monitor.ROOT.parent / "control/backup.py").read_text(encoding="utf-8"))

    def test_people(self):
        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "monitoring.py"
        spec = importlib.util.spec_from_file_location("monitoring", path)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, minqlx=SimpleNamespace(Plugin=type("Plugin", (), dict(add_hook=lambda *args: None)))):
            spec.loader.exec_module(mod)
        t, folder, kicked, plugins = time.time(), self.root / "control", [], {}
        mod.DIRECTORY = self.root
        folder.mkdir()
        for port in (27960, 27961):
            with patch.dict(os.environ, NET_PORT=str(port), MONITORING="1"), patch.object(mod.time, "time", lambda: t - 5):
                plugins[port] = mod.monitoring()
        players = [SimpleNamespace(steam_id=76561198000000001 + n, kick=lambda text, n=n: kicked.append((n, text))) for n in range(2)]
        def entry(number, moment, reason, **more):
            return dict(dict(id=int(moment * 1e9) + number, time=moment, end=moment, port=None, action="ban", error=None, steam="76561198000000002", name="Rude",
                             ports=[27960, 27962], details=[3600, reason]), **more)
        def publish(now, *log, **more):
            (folder / "servers.json").write_text(json.dumps(dict(time=now, states={"27960": "running"}, busy={}, log=log, **more)))
            self.panel.status = self.panel.collect(now)
            with patch.object(mod.time, "time", lambda: now):
                for port, plugin in plugins.items():
                    plugin.expel(players)
        publish(t)
        self.assertFalse(self.panel.status["rights"])
        started = dict(id=1, time=t - 20, end=t - 10, port=27960, action="start", error=None)
        ban = entry(0, t, "Грубость", port=27960)
        publish(t + 1, started, ban, people=True)
        publish(t + 2, started, ban, people=True)
        self.assertEqual(kicked, [(1, "has been banned: Грубость")])
        self.assertTrue(self.panel.status["rights"])
        # It is no request about the server itself.
        self.assertEqual(self.panel.status["servers"][0]["control"]["last"]["action"], "start")
        publish(t + 9, ban, entry(1, t + 8, ""), entry(2, t + 8.5, "", ports=[27962]))
        self.assertEqual(kicked[1:], [(1, "has been banned.")])
        # A panel that starts later finds old entries.
        monitor.Kicks(self.root / "old.state").check(t + 100, [ban])
        self.assertFalse((self.root / "old.state").exists())
        rows = health.timeline(self.panel.health_path, t + 10, 1, "server", 0)["rows"]
        self.assertEqual([(row["name"], row["steam"], json.loads(row["reason"])) for row in rows if row["steam"]][-1],
                         ("Rude", "76561198000000002", ["ban", None, [27960, 27962], 3600, "Грубость"]))

    def test_whitelist(self):
        t, folder, sent = time.time(), self.root / "control", []
        folder.mkdir()
        self.panel.available = True
        def publish(**more):
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={"27960": "running"}, busy={}, log=[dict(id=1, time=t, end=t, port=None, action="white-add", error=None)], **more)))
            self.panel.status = self.panel.collect(t)
        with patch.object(monitor, "send", lambda path, text: sent.append(text)):
            # No filter on the host, or an older service.
            publish()
            self.assertFalse(self.panel.status["whitelist"] or self.panel.command('whitelist {"do":"list"}'))
            publish(whitelist=True)
            self.assertTrue(self.panel.status["whitelist"] and self.panel.command('whitelist {"do":"list"}'))
            self.assertRaises(ValueError, self.panel.command, "whitelist 5")
        self.assertEqual(sent, ['whitelist {"do":"list"}'])
        (folder / "whitelist.json").write_text(json.dumps(dict(request="r", entries=["192.0.2.1"])))
        self.assertIsNone(self.panel.answer_to("whitelist", "other"))
        self.assertEqual(json.loads(self.panel.answer_to("whitelist", "r"))["entries"], ["192.0.2.1"])

    def test_shield(self):
        t, folder, sent = time.time(), self.root / "control", []
        folder.mkdir()
        self.panel.available = True
        state = dict(on=False, stopped=False, able=True, busy=None, answer=None)
        with patch.object(monitor, "send", lambda path, text: sent.append(text)):
            for shield, able in ((None, False), (state, True), (dict(state, on=True), False), (dict(state, on=None), False), (dict(state, able=False), False), (dict(state, busy=dict(time=t)), False)):
                (folder / "servers.json").write_text(json.dumps(dict(time=t, states={}, busy={}, log=[], **(dict(shield=shield) if shield else {}))))
                self.panel.status = self.panel.collect(t)
                self.assertEqual(self.panel.status["shield"], shield)
                self.assertEqual(bool(self.panel.command('shield {"install":true}')), able, shield)
        self.assertEqual(sent, ['shield {"install":true}'])

    def test_password(self):
        config, data = self.root / "config", self.root / "data"
        config.mkdir(), data.mkdir()
        now, first, second = time.time(), b"first-password-1", b"second-password-2"
        (data / "password").write_bytes(first + b"\n")
        app = monitor.application(self.panel, lambda: monitor.password(data, config))
        def ask(password, path="/"):
            statuses = []
            app(dict(PATH_INFO=path, QUERY_STRING="", REQUEST_METHOD="GET", HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:" + password).decode()),
                lambda status, headers: statuses.append(status[:3]))
            return statuses[0]
        with patch.object(monitor.time, "time", lambda: now):
            self.assertEqual([ask(first), ask(second), ask(b""), ask(first, "/login")], ["200", "401", "401", "200"])
            (config / "password").write_bytes(second)
            os.utime(config / "password", (now, now))
            # The page that is open has some time, but its browser has to take the new one.
            self.assertEqual([ask(first), ask(second), ask(first, "/login"), ask(second, "/login"), ask(b"")], ["200", "200", "401", "200", "401"])
            now += 21
            self.assertEqual([ask(first), ask(second)], ["401", "200"])
            # Nobody has looked since the change, the old one gets no time of its own.
            (config / "password").write_bytes(b"third-password-3")
            os.utime(config / "password", (now - 60, now - 60))
            self.assertEqual([ask(second), ask(b"third-password-3")], ["401", "200"])
            # An empty file does not open the panel to everybody.
            (config / "password").write_bytes(b"")
            self.assertEqual([ask(b""), ask(b"third-password-3")], ["401", "200"])
        with self.assertRaises(ValueError):
            monitor.application(self.panel, b"short")

    def test_log(self):
        t = time.time()
        folder = self.root / "control"
        folder.mkdir()
        app = monitor.application(self.panel, b"example-password")
        statuses, sent = [], []
        def ask(path, body=None, query=""):
            env = dict(PATH_INFO=path, QUERY_STRING=query, REQUEST_METHOD="GET" if body is None else "POST", HTTP_X_PANEL=path[1:],
                       CONTENT_LENGTH=str(len(body or "")), HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO((body or "").encode())
            return statuses[-1] if (answer := app(env, lambda status, headers: statuses.append(status[:3]))[0]) == b"" else json.loads(answer)
        crash = dict(name="20261231T100000Z-ffa.log", time=round(t) - 60, port=27960)
        with patch.object(monitor, "send", lambda path, text: sent.append(text)):
            self.assertEqual(ask("/server", 'log {"port":27960}'), "404")
            entries = [dict(id=1, time=t - 90, end=t - 80, port=27960, action="start", error=None), dict(id=2, time=t - 60, end=t - 60, port=27960, action="crash", error=None)]
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={"27960": "running", "27962": "missing"}, busy={}, log=entries, crashes=[crash, dict(crash, port=None)])))
            self.panel.status = self.panel.collect(t)
            ffa, duel = (next(s["control"] for s in self.panel.status["servers"] if s["port"] == port) for port in (27960, 27962))
            self.assertEqual((ffa["log"], duel["log"], ffa["crashes"], duel["crashes"]), (True, False, [dict(name=crash["name"], time=crash["time"])], []))
            # A crash is no answer to a request.
            self.assertEqual(ffa["last"]["action"], "start")
            self.assertEqual(ask("/server", 'log {"port":27960,"request":"abc"}'), "204")
            self.assertIsNone(ask("/log", query="abc"))
            (folder / "log.json").write_text(json.dumps(dict(request="abc", text="строка", denied=0, error=None)), encoding="utf-8")
            self.assertEqual(ask("/log", query="abc")["text"], "строка")
            self.assertIsNone(ask("/log", query="other"))
        self.assertEqual(sent, ['log {"port":27960,"request":"abc"}'])
        journal = health.timeline(self.panel.health_path, t + 1, 1, "problems", 0)
        self.assertEqual(([json.loads(row["reason"])[0] for row in journal["rows"]], journal["counts"]["problems"]), (["crash"], 1))

    def test_planned_restarts(self):
        t, said, done, path = 1000000, [], [], self.root / "plans.json"
        say = lambda now, text, center, port: said.append((round(now - t), port, text, center))
        act = lambda action, port: done.append((action, port))
        panel = plans.Plans(path, say, act)
        def row(people=2, match=True, online=True, stopped=False, busy=None, port=27960):
            return dict(port=port, online=online, players=[{}] * people, match=match, control=dict(state="running", stopped=stopped, busy=busy))
        def run(first, last, panel=panel, **state):
            """The words and the requests of these seconds."""
            for second in range(first, last):
                panel.check(t + second, [row(**state)])
            result = [(at, text, center) for at, _, text, center in said], done[:]
            said.clear(), done.clear()
            return result
        back = "^7Это займёт минуту, возвращайтесь!"
        soon = (240, f"^3Сервер будет перезапущен через минуту. {back}", True)
        last = (290, f"^1Сервер перезапускается через 10 секунд. {back}", True)
        panel.add(t, 27960, "restart", "5")
        rows = [row(), row(port=27961)]
        panel.check(t, rows)
        self.assertEqual((rows[0]["plan"], "plan" in rows[1]), (dict(action="restart", when="5", at=t + 300), False))
        self.assertEqual(run(0, 300), ([(0, f"^3Сервер будет перезапущен через 5 минут. {back}", False), soon, last], []))
        self.assertEqual(run(300, 310), ([], [("restart", 27960)]))
        # The shortest one is said once, not twice.
        panel.add(t, 27960, "stop", "1")
        words, asked = run(0, 70)
        self.assertEqual(([at for at, _, _ in words], asked), ([0, 50], [("stop", 27960)]))
        # Everyone has left. A change of the map is not that.
        panel.add(t, 27960, "restart", "10")
        self.assertEqual((run(0, 5)[1], run(5, 10, people=0)[1], run(10, 12)[1], run(12, 22, people=0)[1]), ([], [], [], []))
        self.assertEqual(run(22, 40, people=0)[1], [("restart", 27960)])
        # After the match, with time to look at the scores.
        panel.add(t, 27960, "restart", "match")
        self.assertEqual(run(0, 2000), ([(0, f"^3После этого матча сервер будет перезапущен. {back}", False)], []))
        self.assertEqual(run(2000, 2005, online=False), ([], []))
        self.assertEqual(run(2005, 2030, match=False), ([(2005, last[1], True)], [("restart", 27960)]))
        # When nobody is there, without a word.
        panel.add(t, 27960, "stop", "empty")
        self.assertEqual(run(0, 2000, match=False), ([], []))
        self.assertTrue(panel.cancel(t, 27960))
        self.assertEqual((panel.cancel(t, 27960), said), (False, []))
        panel.add(t, 27960, "stop", "10")
        said.clear()
        self.assertTrue(panel.cancel(t, 27960))
        self.assertEqual(run(0, 700), ([(0, "^2Остановка отменена, ^7играем дальше.", False)], []))
        # The panel restarts in between. It says and does what is left, once.
        panel.add(t, 27960, "restart", "5")
        run(0, 250)
        again = plans.Plans(path, say, act)
        self.assertEqual(run(255, 400, again), ([last], [("restart", 27960)]))
        self.assertEqual(plans.Plans(path, say, act).plans, {})
        # Too late, or somebody was faster.
        for state, at in ((dict(), 400), (dict(stopped=True), 10), (dict(busy="restart"), 10)):
            panel.add(t, 27960, "restart", "5")
            said.clear()
            self.assertEqual((run(at, at + 5, **state), panel.plans), (([], []), {}))
        for broken in ("", "[]", "[1]", '{"27960":{}}', '{"27960":5}'):
            path.write_text(broken)
            self.assertEqual(plans.Plans(path, say, act).plans, {})

    def test_planned_restarts_over_http(self):
        t, sent, statuses = time.time(), [], []
        folder = self.root / "control"
        folder.mkdir()
        app = monitor.application(self.panel, b"example-password")
        def publish(state="running", **game):
            nonlocal t
            t += 1
            data = dict(time=t, rx=0, tx=0, players=[dict(steam="76561198000000001", name="Nick", ip="192.0.2.1", team="free", ping=9)], **game)
            (self.root / "27960.json").write_text(json.dumps(data))
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={"27960": state}, busy={}, log=[])))
            self.panel.status = self.panel.collect(t)
            return next(s for s in self.panel.status["servers"] if s["port"] == 27960).get("plan")
        def post(body):
            env = dict(PATH_INFO="/plan", QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL="plan", CONTENT_LENGTH=str(len(body)),
                       HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body.encode())
            app(env, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        with patch.object(monitor, "send", lambda path, text: sent.append((path.name, text))), patch.object(monitor.time, "time", lambda: t):
            self.assertIsNone(publish())
            for wrong in ("", "restart 27960", "restart 3 27960", "start 5 27960", "restart 5 2796", "cancel", "cancel 5 27960", "restart 5 27960\n"):
                self.assertEqual(post(wrong), "400", wrong)
            # A plugin of an earlier version cannot warn and does not know about the match.
            self.assertEqual([post(f"restart {when} 27960") for when in ("5", "match", "empty")], ["404", "404", "204"])
            self.assertEqual(post("cancel 27960"), "204")
            self.assertIsNone(publish(heard=1, match=False))
            self.assertEqual([post(body) for body in ("restart match 27960", "restart 5 27961", "cancel 27960")], ["404"] * 3)
            self.assertEqual(post("restart 1 27960"), "204")
            self.assertEqual(publish(heard=1), dict(action="restart", when="1", at=t + 59))
            message, = json.loads((self.root / "message.state").read_text())
            self.assertEqual((message["ports"], message["center"]), ([27960], True))
            self.assertEqual(sent, [])
            t += 60
            self.assertIsNone(publish(heard=1))
            self.assertEqual(sent, [("control.sock", "restart 27960")])

    def test_planned_reboot(self):
        t, sent, statuses = time.time(), [], []
        folder = self.root / "control"
        folder.mkdir()
        app = monitor.application(self.panel, b"example-password")
        player = dict(steam="76561198000000001", name="Nick", ip="192.0.2.1", team="free", ping=9)
        def publish(games, busy=None, rebooting=False, since=1, **more):
            """The servers as {port: (people, whether the plugin can write)}."""
            nonlocal t
            t += 1
            for port, (people, able) in games.items():
                data = dict(time=t, rx=0, tx=0, players=[player] * people, **(dict(heard=1, match=True) if able else {}))
                (self.root / f"{port}.json").write_text(json.dumps(data))
            (folder / "servers.json").write_text(json.dumps(dict(time=t, states={"27960": "running", "27961": "running"}, busy={}, log=[],
                                                                 **{"host": dict(since=since, required=True, busy=busy, rebooting=rebooting), **more})))
            self.panel.status = self.panel.collect(t)
            return (self.panel.status["host"] or {}).get("plan")
        def post(body, path="plan"):
            env = dict(PATH_INFO="/" + path, QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL=path, CONTENT_LENGTH=str(len(body)),
                       HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body.encode())
            app(env, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        def messages():
            return [(message["ports"], message["text"]) for message in json.loads((self.root / "message.state").read_text())]
        with patch.object(monitor, "send", lambda path, text: sent.append(text)), patch.object(monitor.time, "time", lambda: t):
            self.assertIsNone(publish({27960: (1, False), 27961: (0, False)}))
            for wrong in ("reboot", "reboot host", "reboot match host", "reboot 5 27960", "restart 5 host", "reboot 3 host", "cancel hosts"):
                self.assertEqual(post(wrong), "400", wrong)
            # Nobody would hear it, or the service of an earlier version cannot do it, or it is busy.
            self.assertEqual([post("reboot 5 host"), post("reboot empty host"), post("cancel host"), post("cancel host")], ["404", "204", "204", "404"])
            publish({27960: (1, True), 27961: (1, True)}, host={})
            self.assertEqual(post("reboot 5 host"), "404")
            publish({27960: (1, True), 27961: (1, True)}, busy="the backup")
            self.assertEqual(post("reboot 5 host"), "404")
            publish({27960: (1, True), 27961: (1, True)})
            self.assertEqual([post("reboot 1 host"), post("restart 5 27960"), post("stop empty 27960")], ["204"] * 3)
            self.assertEqual(post("restart 10 27961"), "204")
            self.assertEqual(publish({27960: (1, True), 27961: (1, False)}), dict(action="reboot", when="1", at=t + 59))
            self.assertEqual(messages()[0], ([27960, 27961], "^3Сервер будет перезагружен через минуту. ^7Это займёт пару минут, возвращайтесь!"))
            t += 50
            publish({27960: (1, True), 27961: (1, False)})
            self.assertEqual(messages()[-1][0], [27960])
            self.assertEqual(sent, [])
            t += 9
            self.assertIsNone(publish({27960: (1, True), 27961: (1, False)}))
            self.assertEqual(sent, ['host {"reboot":true}'])
            # The restart has become needless, the stop has not.
            self.assertEqual({port: plan["action"] for port, plan in self.panel.plans.plans.items()}, {27960: "stop"})
            # Neither the end nor the start of the servers is a failure.
            for state, expected in ((dict(), False), (dict(rebooting=True), True), (dict(since=t - 60), True), (dict(since=t - 600), False)):
                publish({}, **state)
                self.assertEqual({s["control"]["expected"] for s in self.panel.status["servers"] if s["control"]}, {expected}, state)
            self.assertEqual(post('host {"reboot":true}', "server"), "204")

    def test_cpu_episodes(self):
        t = 10000000
        h = health.Health(self.panel.health_path)
        self.addCleanup(h.db.close)
        zero = {k: (0,0,0) for k in ("cpu", "cpu0", "cpu1")}
        single = {"cpu":(100,100,0), "cpu0":(100,0,0), "cpu1":(0,100,0)}
        full = {"cpu":(300,100,0), "cpu0":(200,0,0), "cpu1":(100,100,0)}
        low = {"cpu":(310,290,50), "cpu0":(205,95,25), "cpu1":(105,195,25)}
        self.assertEqual(health.rates(full, low), {"host":5, "core":5, "steal":25})
        self.assertIsNone(health.rates(full, zero))
        with patch.object(health, "counters", side_effect=[zero,single,full,low,low]):
            h.update(t, [])
            self.assertEqual(h.update(t+1, [])["host"],50)
            counts = health.timeline(self.panel.health_path,t+1,1,"all",0)["counts"]
            self.assertEqual((counts["full"],counts["core_full"]), (0,1))
            h.update(t+2, [])
            event = dict(id=1, time=t+2.2, reason="timeout", name="Bob")
            server = dict(port=27960, time=t+3, players=[], online=True, disconnects=[event])
            h.update(t+3, [server])
            h.update(t+4, [dict(server,time=t+4)])
        result = health.timeline(self.panel.health_path,t+4,1,"all",0)
        self.assertEqual(result["counts"]["full"], 1)
        self.assertEqual(result["counts"]["total"], 2)
        self.assertEqual(result["rows"][0]["host"], 100)
        self.assertEqual(result["rows"][1]["peak_at"], t+2)
        self.assertEqual(result["rows"][1]["end"]-result["rows"][1]["start"], 2)
        self.assertIsNone(h._peaks(t+40)[0])
        h.update(t+health.RETENTION+4000, [])
        self.assertEqual(h.db.execute("SELECT count(*) FROM events WHERE kind='cpu'").fetchone()[0],0)

    def test_minute_history(self):
        path = self.root / "minutes.db"
        h = history.History(path)
        self.addCleanup(h.db.close)
        t = 86400 * 20000
        def server(port, *teams):
            return dict(port=port, online=True, players=[dict(team=team) for team in teams])
        def tick(passed, drop):
            return {"pass": passed, "drop": drop}
        h.add(t, tick([2, 900], [0, 0]), [server(27960, "free", "spectator"), server(27961, "red")])
        h.add(t+5, tick([1, 100], [50, 40]), [])
        # One server is restarting: its last count in this minute stays.
        h.add(t+50, None, [server(27960, "free", "free"), dict(port=27961, online=False)])
        h.add(t+60, tick([3, 10], None), [])
        h.add(t+180, None, [])
        h.add(t+240, None, [])
        self.assertEqual(h.db.execute("SELECT count(*) FROM minutes").fetchone()[0], 2)
        data = history.report(path, t+240, "1h", "mbps")
        self.assertEqual(data["traffic"], [(t, 1, 50), (t+60, 3, None)])
        self.assertEqual(data["online"], [(t, 3, {"27960": 2, "27961": 1})])
        # The packet peak is another tick than the bandwidth peak.
        self.assertEqual(history.report(path, t+240, "24h", "pps")["traffic"], [(t, 900, 0)])
        # Points stand in the middle of a bucket, the first one must reach the left edge.
        for period, (length, step) in history.PERIODS.items():
            for now in (t, t+1, t+59, t+3599):
                self.assertLessEqual(history.window(period, now)[0] + step/2, now - length)
        # A window chosen on the chart: only its minutes, finer when it is short.
        data = history.report(path, t+240, f"{t+30}-{t+90}", "mbps")
        self.assertEqual((data["since"], data["until"], data["step"]), (t, t+90, 60))
        self.assertEqual(data["traffic"], [(t, 1, 50), (t+60, 3, None)])
        self.assertEqual(history.report(path, t+240, f"{t-600}-{t+59}", "mbps")["traffic"], [(t, 1, 50)])
        self.assertEqual([history.window(f"{t}-{t+hours*3600}", t)[2] for hours in (12, 13, 61, 361, 1440)],
                         [60, 300, 1800, 7200, 7200])
        for period in (f"{t}-{t}", f"{t+60}-{t}", f"{t}-{t+2*history.RETENTION+1}"):
            self.assertRaises(ValueError, history.window, period, t)
        h.add(t+history.RETENTION+120, tick([1, 1], None), [])
        h.add(t+history.RETENTION+180, None, [])
        self.assertEqual(h.db.execute("SELECT min(ts) FROM minutes").fetchone()[0], t+history.RETENTION+120)

    def test_time_on_the_maps(self):
        path = self.root / "history.db"
        h = history.History(path)
        self.addCleanup(h.db.close)
        t = 20000 * 86400
        def play(start, minutes, name, people=1, team="free", port=27960):
            for minute in range(minutes):
                h.add(start + minute * 60, None, [dict(port=port, online=True, map=name, players=[dict(team=team)] * people),
                                                  dict(port=27965, online=False)])
        play(t, 10, "Campgrounds")
        play(t + 600, 5, "asylum")
        play(t + 900, 5, "asylum", people=0)
        play(t + 1200, 5, "asylum", team="spectator")
        play(t + 86400, 3, "campgrounds", people=4)
        play(t + 86400 + 300, 2, "trinity", port=27961)
        h.flush()
        self.assertEqual(history.played(path, 27960, t + 90000), dict(campgrounds=13, asylum=5))
        self.assertEqual(history.played(path, 27961, t + 90000), dict(trinity=2))
        self.assertEqual(history.played(path, 27960, t + 90 * 86400), dict(campgrounds=3))
        play(t + 366 * 86400, 2, "trinity")
        h.flush()
        self.assertEqual(h.db.execute("SELECT min(day) FROM maps").fetchone()[0], 20001)

    def test_load_history(self):
        path = self.root / "minutes.db"
        t = 86400 * 20000
        db = history.sqlite3.connect(path)
        with db:
            db.execute("""CREATE TABLE minutes(ts INTEGER PRIMARY KEY, mbps_pass REAL, mbps_drop REAL,
                          pps_pass REAL, pps_drop REAL, online INTEGER, servers TEXT)""")
            db.execute("INSERT INTO minutes VALUES (?,1,0,10,0,NULL,NULL)", (t-60,))
        db.close()
        h = history.History(path)
        self.addCleanup(h.db.close)
        for offset, load in [(0, (10, 20, 30)), (1, (30, 100, 32)), (2, None), (3, (None, None, 34)),
                             (60, (5, 90, 40)), (120, None)]:
            h.add(t+offset, None, [], load)
        self.assertEqual(history.report(path, t+120, "1h", "mbps")["load"], [(t, 20, 60, 32), (t+60, 5, 90, 40)])
        data = history.report(path, t+120, "24h", "mbps")
        # The busiest minute of a longer bucket, older rows have no load.
        self.assertEqual(data["load"], [(t, 20, 90, 40)])
        self.assertEqual(data["traffic"], [(t-300, 1, 0)])

    def test_live_load(self):
        t = time.time()
        host = dict(ram=[500, 2000], swap=[0, 0])
        with patch.object(monitor, "memory", return_value=host):
            for offset in (0, .5, 1, 1.5, 2):
                self.panel.status = self.panel.collect(t+offset)
        self.assertEqual(self.panel.status["memory"], host)
        load = json.loads(self.panel.response(300, 1))["load"]
        self.assertEqual([(round(p[0]-t), *p[1:]) for p in load], [(n, None, None, 25) for n in range(3)])
        for seconds in (1800, 3600):
            self.assertEqual(json.loads(self.panel.response(seconds, 1))["load"], [])

    def test_attacks_in_timeline_and_marks(self):
        t = 10000000
        h = health.Health(self.panel.health_path)
        self.addCleanup(h.db.close)
        with h.db:
            for i, (reason, stamp) in enumerate([("quit", t+5), ("timeout", t+60), ("timeout", t+500)]):
                h.db.execute("INSERT INTO events(id,kind,start,end,port,reason) VALUES(?,?,?,?,?,?)",
                             (str(i), "disconnect", stamp, stamp, 27960, reason))
        attack = dict(start=t, end=t+30, peak_mbps=400, peak_pps=90000)
        def rows(kind, page=0):
            return health.timeline(self.panel.health_path, t+600, 1, kind, page, [attack])
        result = rows("all")
        self.assertEqual([(r["kind"], r["end"]-t, r.get("attack")) for r in result["rows"]],
                         [("disconnect", 500, False), ("disconnect", 60, True),
                          ("attack", 30, None), ("disconnect", 5, True)])
        self.assertEqual((result["counts"]["attacks"], result["counts"]["total"]), (1, 4))
        self.assertEqual([result["counts"][k] for k in ("problems", "cpu", "unbans")], [3, 0, 0])
        self.assertEqual([r.get("reason") for r in rows("problems")["rows"]], ["timeout", "timeout", None])
        # The one lost long after it does not count.
        self.assertEqual([(r["kind"], r["lost"], r["left"]) for r in rows("attack")["rows"]], [("attack", 1, 1)])
        self.assertEqual(len(rows("disconnect")["rows"]), 3)
        self.assertEqual(rows("all", 1)["rows"], [])
        with h.db:
            for i in range(60):
                h.db.execute("INSERT INTO events(id,kind,start,end) VALUES(?,'gap',?,?)", (f"g{i}", t-i, t-i))
        first, second = rows("all"), rows("all", 1)
        self.assertTrue(first["more"])
        self.assertFalse(second["more"])
        self.assertEqual(len(first["rows"]) + len(second["rows"]), 64)
        marks = health.marks(self.panel.health_path, t-3000, t+600, [attack])
        self.assertEqual(marks["attacks"], [(t, t+30, 400, 90000)])
        self.assertEqual([m[4] for m in marks["lost"] if m[1] == "disconnect"], ["timeout", "timeout"])
        self.assertEqual((len(marks["lost"]), marks["lost"][-1][0]), (62, t+500))
        later = health.marks(self.panel.health_path, t+40, t+100, [attack])
        self.assertEqual((later["attacks"], [m[0] for m in later["lost"]]), ([], [t+60]))
        self.assertEqual(health.marks(self.panel.health_path, t-100, t-1, [attack])["attacks"], [])

    def test_attack_messages(self):
        sent = []
        alerts = notify.Alerts(sent.append)
        def wave(start):
            return dict(start=start, end=start+10, peak_mbps=1234.5, peak_pps=90000, packets=1000,
                        dropped=900, bans=4, megabytes=50, partial=False, dry_run=False)
        first, second = wave(1000), wave(1060)
        alerts.check(1003, first, [])
        first["peak_mbps"] = 2000
        alerts.check(1010, first, [])
        alerts.check(1030, None, [])
        alerts.check(1065, second, [])
        alerts.check(1189, None, [])
        self.assertEqual(len(sent), 1)
        self.assertIn("до <b>1 234 Мбит/с</b>, 90 000 PPS", sent[0])
        alerts.check(1190, None, [])
        alerts.check(1300, None, [])
        self.assertEqual(len(sent), 2)
        for part in ("1 мин, волн 2", "2 000 Мбит/с", "90,0%", "Банов: 8"):
            self.assertIn(part, sent[1])
        alerts.check(2000, dict(wave(2000), interrupted=True), [])
        alerts.check(2200, None, [])
        self.assertIn("Данные фильтра пропали", sent[3])
        self.assertNotIn("Откуда", sent[1])

    def test_attack_messages_count_the_players(self):
        def game(name, players, online=True):
            return dict(port=len(name), name=name, online=online, time=1000, players=[{}] * players)
        def first(*servers, dry_run=False):
            sent = []
            wave = dict(start=1000, end=1010, peak_mbps=1200, peak_pps=90000, dry_run=dry_run)
            notify.Alerts(sent.append).check(1003, wave, servers)
            return sent[0].split("\n")[2:]
        self.assertEqual(first(game("Duel", 2), game("FFA", 5), game("CA", 0), dict(port=1, name="TDM", online=False)),
                         ["Игроков сейчас: <b>7</b> (FFA 5, Duel 2)"])
        self.assertEqual(first(game("FFA", 0), dry_run=True),
                         ["Игроков на серверах нет", "Фильтр в режиме симуляции, трафик не блокируется"])
        self.assertEqual(first(dict(port=1, name="TDM", online=False)), [])

        # The journal counts those who left in all the waves and in the minute after the last one.
        t = time.time() - 600
        self.assertIsNone(self.panel.gone(t, t + 70))
        bot = notify.Telegram("1:a", 5)
        self.panel.notify_through(bot)
        self.panel.health = health.Health(self.panel.health_path)
        with self.panel.health.db as db:
            for i, (reason, port, after) in enumerate([
                    ("quit", 27960, -5), ("timeout", 27960, 5), ("quit", 27960, 30), ("lost", 27962, 65),
                    ("timeout", 27960, 125), ("kick", 27960, 20), ("timeout", 27960, 200)]):
                db.execute("INSERT INTO events(id,kind,start,end,port,reason) VALUES(?,'disconnect',?,?,?,?)",
                           (str(i), t + after, t + after, port, reason))
        wave = dict(peak_mbps=1200, peak_pps=90000, packets=1000, dropped=900, bans=8, megabytes=500, partial=False,
                    dry_run=False)
        waves = [dict(wave, start=t, end=t + 10), dict(wave, start=t + 60, end=t + 70)]
        for now, attack in ((3, waves[0]), (63, waves[1]), (190, None)):
            self.panel.alerts.check(t + now, attack, [])
        bot.queue.get_nowait()
        expected = "Банов: 16\n\nПотеряли связь: <b>3</b>\nВышли сами: <b>1</b>"
        self.assertTrue(bot.queue.get_nowait()[1].endswith(expected))
        self.panel.incidents, self.panel.status = waves[::-1], dict(time=t)
        self.assertTrue(self.panel.answer("last", timezone.utc).endswith(expected))
        # Too old for the journal, which is not the same as nobody.
        self.assertIsNone(self.panel.gone(t - health.RETENTION, t))

    def test_attack_message_names_the_sources(self):
        sent = []
        alerts = notify.Alerts(sent.append)
        wave = dict(peak_mbps=1200, peak_pps=90000, packets=1000, dropped=900, bans=8, megabytes=500, partial=False,
                    dry_run=False)
        first = dict(wave, start=36000, end=36010, countries={"BR": 5, "??": 1}, cities=[("BR", "Belém", 3), ("??", "", 1)])
        second = dict(wave, start=36060, end=36090, countries={"BR": 1, "IN": 1}, cities=[("BR", "Belém", 1)])
        alerts.check(36003, first, [])
        alerts.check(36065, second, [])
        alerts.check(36210, None, [])
        self.assertEqual(sent[1].split("\n"), [
            "✅ <b>Атака прекратилась</b>", "10:00–10:01 UTC, 2 мин, волн 2", "",
            "Пик: <b>1 200 Мбит/с</b>, 90 000 PPS", "В среднем: 200 Мбит/с", "Объём: 1,0 ГБ",
            "Отброшено: <b>90,0%</b> пакетов", "Банов: 16", "", "Откуда: 🇧🇷 BR 75%, неизвестно 12%, 🇮🇳 IN 12%",
            "Больше всего: Belém 4"])

    def test_time_zone_of_the_messages(self):
        def zone(hours):
            return timezone(timedelta(hours=hours))
        for hours, text in ((0, "10:00–10:30 UTC"), (3, "13:00–13:30 UTC+3"), (5.75, "15:45–16:15 UTC+5:45"),
                            (-3.5, "06:30–07:00 UTC-3:30")):
            self.assertEqual(notify.clock(zone(hours), "%H:%M", 36000, 37800), text)
        self.assertEqual(notify.clock(zone(15), "%d.%m %H:%M", 36000), "02.01 01:00 UTC+15")

        bot, sent = notify.Telegram("1:a", 5), []
        alerts = notify.Alerts(sent.append, 3, bot.show)
        wave = dict(start=36000, end=36060, peak_mbps=1200, peak_pps=90000, packets=1000, dropped=900, bans=8,
                    megabytes=500, partial=False, dry_run=False)
        alerts.check(36003, wave, [])
        # Changed in the panel while the attack goes on.
        bot.zone = zone(3)
        alerts.check(36210, None, [])
        self.assertIn("\n13:00–13:01 UTC+3, 1 мин\n", sent[1])
        with patch.object(bot, "deliver") as deliver, patch.object(notify.time, "time", return_value=36100):
            bot.process(36000, "text", None)
        deliver.assert_called_once_with("text\n\n<i>Сообщение от 01.01 13:00 UTC+3</i>")

    @unittest.skipUnless(zoneinfo.available_timezones(), "needs the tzdata package")
    def test_time_zone_by_name(self):
        path = self.root / "telegram.json"
        # The last one is an old name that a browser may still use.
        for name in ("UTC", "Europe/Moscow", "Asia/Calcutta"):
            notify.Telegram("1:a", 5, zone=name).save(path)
            self.assertEqual(str(notify.Telegram.load(path).zone), name)
        # Daylight saving time.
        berlin = notify.Telegram("1:a", zone="Europe/Berlin")
        self.assertEqual([berlin.show("%H:%M", t) for t in (1767225600, 1782864000)], ["01:00 UTC+1", "02:00 UTC+2"])

    def test_course_of_an_attack(self):
        d = monitor.Detector(20, 20000, self.archive)
        for i in range(1000):
            d.add(dict(sample(1000.5 + i), drop=[500 if i == 700 else 40, 20000]))
        points = d.current["series"]["points"]
        self.assertEqual(d.current["series"]["step"], 8)
        self.assertLessEqual(len(points), monitor.POINTS)
        self.assertEqual([p[0] for p in points], list(range(len(points))))
        # The highest tick survives, both rates of a point belong to it.
        self.assertEqual(max(points, key=lambda p: p[2]), [87, 2, 500, 300, 20000])
        d.finish()
        d = monitor.Detector(20, 20000, self.archive)
        self.assertEqual(d.events[0]["series"]["points"], points)
        d.add(sample(5000, None))
        self.assertIsNone(d.current)

    def test_attack_survives_a_restart_of_the_panel(self):
        def flood(d, start, count):
            for i in range(count):
                d.add(dict(sample(start + i), drop=[600, 60000]))
        d = monitor.Detector(20, 20000, self.archive)
        flood(d, 1000, 2)
        self.assertIsNone(monitor.Detector(20, 20000, self.archive).current)
        flood(d, 1002, 100)
        d.current.update(countries={"BR": 5}, cities=[("BR", "Belém", 3)])
        d.drafted = 0
        flood(d, 1102, 1)
        # Another process goes on with the same attack.
        d = monitor.Detector(20, 20000, self.archive)
        flood(d, 1110, 20)
        self.assertEqual((d.current["start"], d.current["end"], d.current["confirmed"]), (999, 1129, True))
        self.assertEqual(len(d.events), 0)
        self.panel.detector = d
        self.panel.origins = {}
        self.panel.ban_origins(dict(banned_ips=["192.0.2.1"]))
        self.assertEqual(d.current["countries"]["BR"], 5)
        self.assertEqual(sum(d.current["countries"].values()), 6)
        for t in range(1130, 1145):
            d.add(dict(sample(t), drop=[0, 0]))
        self.assertEqual([(e["start"], e["interrupted"]) for e in d.events], [(999, False)])
        self.assertIsNone(monitor.Detector(20, 20000, self.archive).current)
        # A long absence ends it, a flood after that is another attack.
        flood(d, 2000, 10)
        d = monitor.Detector(20, 20000, self.archive)
        flood(d, 2100, 5)
        self.assertEqual([(e["start"], e["interrupted"]) for e in d.events], [(1999, True), (999, False)])
        self.assertEqual(d.current["start"], 2099)

    def test_large_files_are_read_whole(self):
        # A hundred attacks with the longest course.
        points = [[i, 1000.12, 1249.99, 130000.0, 130991.0] for i in range(monitor.POINTS)]
        events = [dict(start=i, end=i + 600, confirmed=True, series=dict(step=4, points=points)) for i in range(100, 0, -1)]
        self.archive.write_text(json.dumps(events))
        self.assertGreater(self.archive.stat().st_size, 10**6)
        self.assertEqual(list(monitor.Detector(20, 20000, self.archive).events), events)
        # As many bans as the filter names at most.
        ips = [f"203.100.{100 + i // 250}.{i % 250}" for i in range(10000)]
        (self.root / "eth0.json").write_text(json.dumps(dict(sample(time.time()), bans=len(ips), banned_ips=ips)))
        self.assertEqual(self.panel.collect(time.time())["xdp"]["origins"]["total"], 10000)

    def test_unreadable_archive_is_kept(self):
        for damaged in ('[{"start": 1', '{}'):
            self.archive.write_text(damaged)
            with self.assertLogs(level="ERROR"):
                d = monitor.Detector(20, 20000, self.archive)
            self.assertEqual(len(d.events), 0)
            for i in range(3):
                d.add(sample(1000 + i))
            d.finish()
            self.assertEqual(len(json.loads(self.archive.read_text())), 1)
            self.assertEqual(self.archive.with_suffix(".damaged").read_text(), damaged)

    def test_packets_dropped_by_size(self):
        d = monitor.Detector(20, 20000, self.archive)
        for i in range(3):
            d.add(dict(sample(1000 + i), drop_oversize=[29, 19000]))
        self.assertEqual((d.current["dropped"], d.current["oversize"]), (60000, 57000))
        # A filter without this counter leaves it unknown, not smaller than it was.
        d.add(sample(1003))
        d.add(dict(sample(1004), drop_oversize=[29, 19000]))
        self.assertIsNone(monitor.brief(d.current)["oversize"])

    def test_attack_report(self):
        t = int(time.time()) // 60 * 60 - 3600
        self.panel.minutes = h = history.History(self.panel.minutes_path)
        self.panel.health = health.Health(self.panel.health_path)
        self.addCleanup(lambda: h.db.close())
        with h.db:
            for i, (online, cpu) in enumerate([(8, 10), (9, 10), (9, 70), (4, 60), (5, 10)]):
                h.db.execute("INSERT INTO minutes VALUES (?,1,?,100,?,?,'{}',?,?,30)", (t - 120 + 60 * i, 900, 80000, online, cpu, cpu + 5))
        with self.panel.health.db as db:
            for i, (reason, stamp, port) in enumerate([("timeout", 5, 27960), ("lost", 80, 27960), ("timeout", 90, 27961),
                                                       ("quit", 6, 27960), ("timeout", 300, 27960)]):
                db.execute("INSERT INTO events(id,kind,start,end,port,reason,name) VALUES(?,'disconnect',?,?,?,?,'Nick')",
                           (str(i), t + stamp, t + stamp, port, reason))
        attack = dict(start=t + 2.5, end=t + 65, peak_mbps=900, peak_pps=80000, bans=2, countries={"BR": 2},
                      cities=[["BR", "Belém", 2]], city_count=1, series=dict(step=2, points=[[0, 1, 900, 100, 80000]]))
        old = {k: v for k, v in attack.items() if k not in ("countries", "cities", "city_count", "series")}
        self.panel.incidents = [attack, dict(old, start=t - 60)]
        app = monitor.application(self.panel, b"example-password")
        def ask(query):
            statuses = []
            body = app(dict(PATH_INFO="/attack", QUERY_STRING=query, HTTP_AUTHORIZATION="Basic " +
                            base64.b64encode(b"admin:example-password").decode()), lambda status, headers: statuses.append(status[:3]))
            return statuses[0], body[0] and json.loads(body[0])
        status, data = ask(str(t + 2))
        self.assertEqual((status, data["step"], data["points"], data["coarse"]), ("200", 2, [[t + 3.5, 1, 900, 100, 80000]], False))
        self.assertEqual(data["impact"], dict(before=9, least=4, cpu=70, core=75))
        self.assertEqual(data["lost"], [[27960, 2, 1], [27961, 1, 0]])
        # The other attack a minute earlier makes the time before this one unusual.
        self.assertIsNone(data["left_before"])
        def before(now, incidents=()):
            return health.usual_quits(self.panel.health_path, t + 100, t + 130, now, incidents)
        self.assertEqual((before(t + 9999), before(t + 110), before(t + 9999, [attack])), (0, 0, None))
        with self.panel.health.db as db:
            for i, stamp in enumerate((9, 11, 99, 101)):
                db.execute("INSERT INTO events(id,kind,start,end,port,reason) VALUES(?,'disconnect',?,?,27960,'quit')",
                           (f"q{i}", t + stamp, t + stamp))
        self.assertEqual((before(t + 9999), before(t + 110)), (2, 1))
        self.assertEqual((data["cities"], data["city_count"]), ([["BR", "Belém", 2]], 1))
        self.assertNotIn("Nick", str(data))
        # Recorded before the course was kept: minutes stand in for it.
        status, data = ask(str(t - 60))
        self.assertEqual((data["step"], data["coarse"], data["cities"]), (60, True, []))
        self.assertEqual([p[0] - t for p in data["points"]], [-30, 30, 90])
        self.assertEqual([ask(q)[0] for q in ("5", "x", "")], ["404", "400", "400"])
        rows = health.timeline(self.panel.health_path, t + 3600, 24, "attack", 0, self.panel.incidents)["rows"]
        self.assertEqual((len(rows), [k for k in rows[0] if k in ("series", "cities")]), (2, []))

    def test_server_messages(self):
        sent = []
        alerts = notify.Alerts(sent.append)
        def on(port, t, players=0):
            return dict(port=port, name=f"S{port}", online=True, time=t, players=[{}]*players)
        def off(port):
            return dict(port=port, name=f"S{port}", online=False)
        # Never seen by this process: not news.
        alerts.check(100, None, [off(1), off(2)])
        alerts.check(1000, None, [on(1, 1000, 4), on(2, 1000)])
        alerts.check(1011, None, [off(1), off(2)])
        alerts.check(1012, None, [off(1), off(2)])
        self.assertEqual(sent, ["🔴 <b>S1</b> не отвечает. На сервере было людей: 4"])
        alerts.check(1060, None, [on(1, 1060), on(2, 1060)])
        self.assertEqual(sent[1:], ["✅ <b>S1</b> снова на связи, перерыв 1 мин"])
        alerts.check(1361, None, [on(1, 1361), off(2)])
        alerts.check(1400, None, [on(1, 1400), off(2)])
        self.assertEqual(sent[2:], ["🔴 <b>S2</b> не отвечает уже 5 мин. Сервер был пуст"])

    def test_lost_players_message(self):
        sent = []
        alerts = notify.Alerts(sent.append)
        def game(name, *events):
            return dict(port=len(name), name=name, online=True, time=0, players=[],
                        disconnects=[dict(id=i, time=t, reason=r, name="Secret") for i, t, r in events])
        alerts.check(1000, None, [game("FFA", (1, 990, "timeout"), (2, 1000, "timeout"), (3, 1000, "quit"))])
        three = game("FFA", (2, 1000, "timeout"), (4, 1001, "lost"))
        alerts.check(1002, None, [three, game("Duel", (2, 1002, "timeout"))])
        alerts.check(1005, None, [three, game("Duel", (2, 1002, "timeout"), (5, 1004, "timeout"))])
        self.assertEqual(sent, [])
        alerts.check(1012, None, [])
        self.assertEqual(sent, ["⚠️ <b>Игроки теряют связь</b>: 4 за минуту\nFFA 2, Duel 2"])
        alerts.check(1100, None, [game("FFA", *((i, 1100, "timeout") for i in range(10, 20)))])
        alerts.check(1111, None, [])
        self.assertEqual(len(sent), 1)

    def test_telegram_delivery(self):
        def reply(code, **body):
            return HTTPError("https://secret", code, "", {}, io.BytesIO(json.dumps(body).encode()))
        path = self.root / "telegram.json"
        self.assertIsNone(notify.Telegram.load(path))
        for bad in ("{", "[]", "{}", '{"token": "1:a b"}', '{"token": "1:a", "chat_id": "x y"}',
                    '{"token": "1:a", "chat_id": 5, "message_thread_id": "7"}',
                    '{"token": "1:a", "timezone": "Mars/Base"}', '{"token": "1:a", "timezone": "../x"}',
                    '{"token": "1:a", "timezone": 3}', '{"token": "1:a", "commands": "no"}', '{"token": "1:a", "digest": "24:00"}',
                    '{"token": "1:a", "digest": 9}'):
            path.write_text(bad)
            with self.assertRaises(ValueError):
                notify.Telegram.load(path)
        path.write_text('{"token": "1:SECRET", "chat_id": -100, "name": "ql4"}')
        bot = notify.Telegram.load(path)
        bot.send("text")
        bot.send("other")
        delays = []
        answers = [URLError("no route"), reply(429, description="slow down", parameters={"retry_after": 40}),
                   io.BytesIO(b'{"ok":true,"result":{}}'), reply(401, description="Unauthorized")]
        with patch.object(notify, "urlopen", side_effect=answers) as post, self.assertLogs(level="WARNING") as logs:
            bot.process(*bot.queue.get(), delays.append)
            self.assertIsNone(bot.error)
            bot.process(*bot.queue.get(), delays.append)
        self.assertEqual(delays, [5, 40])
        self.assertEqual(bot.error, "Unauthorized")
        self.assertNotIn("SECRET", str(logs.output))
        message = json.loads(post.call_args_list[2].args[0].data)
        self.assertEqual((message["chat_id"], message["text"]), (-100, "<b>ql4</b> · text"))
        self.assertEqual(message["parse_mode"], "HTML")
        self.assertNotIn("message_thread_id", message)
        with patch.object(notify, "urlopen", side_effect=URLError("down")), self.assertLogs(level="WARNING"):
            bot.process(time.time() - notify.EXPIRE - 1, "old", delays.append)
        self.assertEqual(len(delays), 2)

    def test_formatted_messages(self):
        bot, sent = notify.Telegram("1:a", 5, name="A & <B>"), []
        def call(method, **params):
            sent.append(params)
            if refusal and "parse_mode" in params:
                raise notify.Rejected(refusal)
        refusal = None
        with patch.object(bot, "call", call):
            bot.deliver(bot.signed("<b>Text</b>"))
            self.assertEqual((sent[-1]["text"], sent[-1]["parse_mode"]), ("<b>A &amp; &lt;B&gt;</b> · <b>Text</b>", "HTML"))
            # Too long to keep the tags whole.
            bot.deliver("<b>" + "&amp;" * 5000 + "</b>")
            self.assertEqual((sent[-1]["text"], "parse_mode" in sent[-1]), ("&" * 4000, False))
            # A mistake in the tags must not lose the news.
            refusal = "Bad Request: can't parse entities: Unsupported start tag"
            with self.assertLogs(level="WARNING"):
                bot.deliver(bot.signed("<b>Text</b>"))
            self.assertEqual((sent[-1]["text"], "parse_mode" in sent[-1]), ("A & <B> · Text", False))
            refusal = "Forbidden: bot was blocked by the user"
            self.assertRaises(notify.Rejected, bot.deliver, "text")
        wave = dict(self.wave(1), countries={"BR": 1}, cities=[("BR", "A<b>&", 1)])
        self.assertIn("Больше всего: A&lt;b&gt;&amp; 1", self.ask("last", [wave]))

    def test_messages_with_a_table(self):
        bot, sent = notify.Telegram("1:a", 5, topic=7), []
        def call(method, **params):
            sent.append((method, params))
            if method in refused:
                raise notify.Rejected("Bad Request")
        refused = []
        text = "<b>Title</b>\nA\n\nB\n" + commands.table(("День", "Мин"), ("пн", "5"), ("вт", "")) + "\n\nC"
        with patch.object(bot, "call", call):
            bot.deliver(text)
            self.assertEqual(sent, [("sendRichMessage", dict(chat_id=5, message_thread_id=7, rich_message=dict(
                skip_entity_detection=True, html="<p><b>Title</b><br>A</p><p>B</p><table bordered striped>"
                '<tr><th>День</th><th align="right">Мин</th></tr><tr><td>пн</td><td align="right">5</td></tr>'
                '<tr><td>вт</td><td align="right"></td></tr></table><p>C</p>')))])
            # Any refusal leaves the table of an ordinary message.
            refused = ["sendRichMessage"]
            with self.assertLogs(level="WARNING"):
                bot.deliver(text)
            self.assertEqual((sent[-1][0], sent[-1][1]["text"], sent[-1][1]["parse_mode"]),
                             ("sendMessage", "<b>Title</b>\nA\n\nB\n<pre>День  Мин\nпн      5\nвт</pre>\n\nC", "HTML"))
            refused = ["sendRichMessage", "sendMessage"]
            with self.assertLogs(level="WARNING"):
                self.assertRaises(notify.Rejected, bot.deliver, text)

    def test_bot_connected_from_the_panel(self):
        def wait(ready):
            until = time.time() + 5
            while not ready():
                self.assertLess(time.time(), until, connection.state())
                time.sleep(.01)
        def telegram(request, timeout):
            method, params = request.full_url.rsplit("/", 1)[1], json.loads(request.data)
            if "BAD" in request.full_url:
                raise HTTPError("https://secret", 401, "", {}, io.BytesIO(b'{"description": "Unauthorized"}'))
            if method == "getMe":
                result = dict(username="ql_bot")
            elif method == "getUpdates":
                time.sleep(.01)
                result = [u for u in updates if u["update_id"] >= params.get("offset", 0)]
            else:
                sent.append((params["chat_id"], params["text"]))
                result = {}
            return io.BytesIO(json.dumps(dict(ok=True, result=result)).encode())
        def message(number, text, chat, kind="message"):
            updates.append({"update_id": number, kind: dict(text=text, chat=chat)})
        def connect():
            connection = notify.Connection(host, own, self.panel.notify_through)
            self.addCleanup(lambda: connection.use(None))
            self.addCleanup(connection.ask, '{"cancel": true}')
            return connection
        host, own, updates, sent = self.root / "host.json", self.root / "telegram.json", [], []
        change = patch.object(notify, "urlopen", telegram)
        change.start()
        self.addCleanup(change.stop)
        connection = self.panel.connection = connect()
        app = monitor.application(self.panel, b"example-password")
        def post(body, method="POST", **extra):
            statuses, body = [], body.encode()
            env = dict(PATH_INFO="/telegram", QUERY_STRING="", REQUEST_METHOD=method, HTTP_X_PANEL="telegram",
                       CONTENT_LENGTH=str(len(body)), HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body)
            answer = app({**env, **extra}, lambda status, headers: statuses.append(status[:3]))
            return statuses[0] if method == "POST" else json.loads(answer[0])
        good = '{"token": "1:SECRET", "name": " Мой  хост ", "timezone": "UTC", "commands": true, "digest": ""}'
        for refused in (dict(HTTP_AUTHORIZATION=""), dict(HTTP_X_PANEL=""), dict(HTTP_SEC_FETCH_SITE="cross-site")):
            self.assertIn(post(good, **refused), ("401", "403"))
        for body in ("", "[]", "{}x", *('{"token": %s, "name": "", "timezone": "%s", "commands": true, "digest": ""}' % pair for pair in (
                ('"a/b"', "UTC"), ("5", "UTC"), ("true", "UTC"), ('"1:a"', "Mars/Base")))):
            self.assertEqual(post(body), "400", body)
        for body in ("{}", '{"test": true}', '{"name": "x", "timezone": "UTC", "commands": true, "digest": ""}', '{"name": "x"}', '{"other": true}'):
            self.assertEqual(post(body), "404", body)
        self.assertFalse(connection.state()["pending"])

        self.assertEqual(post('{"token": "1:BAD", "name": "", "timezone": "UTC", "commands": true, "digest": ""}'), "204")
        wait(lambda: connection.state()["failure"] == "Unauthorized")
        self.assertEqual(post(good), "204")
        wait(lambda: connection.state()["pending"]["bot"])
        state = post("", "GET")
        self.assertNotIn("SECRET", json.dumps(state))
        code = state["pending"]["code"]
        # Strangers do not know the code.
        message(1, "/start", dict(id=1, first_name="Stranger"))
        message(2, "/start 00000000 " + code, dict(id=1, first_name="Stranger"))
        message(3, "/start@ql_bot " + code, dict(id=-100, title="Админы"), "channel_post")
        wait(lambda: sent)
        self.assertEqual(sent, [(-100, "<b>Мой хост</b> · ✅ Уведомления мониторинга подключены")])
        state = connection.state()
        self.assertEqual((state["connected"], state["bot"], state["chat"], state["name"], state["pending"]),
                         (True, "ql_bot", "Админы", "Мой хост", None))
        self.assertIs(self.panel.telegram, connection.bot)
        self.assertTrue(self.panel.alerts)
        if os.name == "posix":
            self.assertEqual(own.stat().st_mode & 0o777, 0o600)

        for body in ('{"name": "x", "timezone": "Mars/Base", "commands": true, "digest": ""}', '{"name": "x", "timezone": "UTC", "commands": "no", "digest": ""}',
                     '{"name": "x", "timezone": "UTC", "commands": false, "digest": "9:00"}'):
            self.assertEqual(post(body), "400")
        self.assertEqual((connection.bot.name, connection.bot.commands), ("Мой хост", True))
        with patch.object(notify, "ZoneInfo", lambda name: timezone(timedelta(hours=3), name)):
            self.assertEqual(post('{"name": "ql4", "timezone": "Europe/Moscow", "commands": false, "digest": "09:00"}'), "204")
            self.assertEqual(json.loads(own.read_text(encoding="utf-8"))["timezone"], "Europe/Moscow")
            for state in (connect().state(), connection.state()):
                self.assertEqual((state["timezone"], state["commands"], state["digest"]), ("Europe/Moscow", False, "09:00"))
        self.assertEqual(post('{"name": "ql4", "timezone": "UTC", "commands": true, "digest": ""}'), "204")
        self.assertEqual(post('{"test": true}'), "204")
        wait(lambda: len(sent) == 2)
        self.assertEqual(sent[1], (-100, "<b>ql4</b> · Проверка уведомлений мониторинга"))
        # Survives a restart, and a file made on the host comes before it.
        self.assertEqual(connect().state()["chat"], "Админы")
        host.write_text('{"token": "2:HOST", "chat_id": 7}')
        fixed = connect()
        self.assertTrue(fixed.state()["fixed"])
        self.assertEqual([fixed.ask(body) for body in (good, '{"name": "x", "timezone": "UTC", "commands": true, "digest": ""}', '{"remove": true}', '{"test": true}')],
                         [False, False, False, True])
        self.assertTrue(own.exists())

        with patch.object(notify, "LINK", -1):
            post(good)
            wait(lambda: connection.state()["failure"] == "expired")
        self.assertTrue(connection.state()["connected"], "the old bot works until another is connected")
        old = connection.bot
        self.assertEqual(post('{"remove": true}'), "204")
        self.assertTrue(old.closed.is_set())
        self.assertFalse(own.exists())
        self.assertEqual((connection.state()["connected"], self.panel.telegram, self.panel.alerts), (False, None, None))

    def test_bot_writes_to_the_topic_of_the_command(self):
        group = dict(id=-100, title="Админы", is_forum=True)
        created = dict(forum_topic_created=dict(name="Сервер"))
        for message, expected in (
                (dict(chat=group), (-100, None, "Админы")),
                (dict(chat=group, message_thread_id=9), (-100, None, "Админы")),
                (dict(chat=group, message_thread_id=7, is_topic_message=True), (-100, 7, "Админы / 7")),
                (dict(chat=group, message_thread_id=7, is_topic_message=True, reply_to_message=created),
                 (-100, 7, "Админы / Сервер"))):
            self.assertEqual(notify.place(message), expected)

        own, bot = self.root / "telegram.json", notify.Telegram("1:a")
        connection = notify.Connection(self.root / "host.json", own, lambda bot, error: None)
        self.addCleanup(lambda: connection.use(None))
        connection.pending = dict(bot=bot)
        with patch.object(notify, "urlopen", side_effect=lambda *a, **k: io.BytesIO(b'{"result": {}}')) as post:
            connection.connect(connection.pending, message)
            until = time.time() + 5
            while not bot.attempts and time.time() < until:
                time.sleep(.01)
            # Kept across a restart.
            notify.Telegram.load(own).deliver("text")
        sent = [json.loads(call.args[0].data) for call in post.call_args_list]
        self.assertEqual([(m["chat_id"], m["message_thread_id"]) for m in sent], [(-100, 7)] * 2)
        self.assertEqual(connection.state()["chat"], "Админы / Сервер")

    # Monday, 20 July 2026, 15:00 in UTC+3.
    NOON, ZONE = 1784548800, timezone(timedelta(hours=3))

    def wave(self, start, minutes=10, mbps=500, **extra):
        """A wave that began this many hours before NOON."""
        start = self.NOON - start * 3600
        return dict(dict(start=start, end=start + minutes * 60, peak_mbps=mbps, peak_pps=80000, packets=1000, dropped=900,
                         bans=2, megabytes=3000, partial=False, dry_run=False, interrupted=False), **extra)

    def ask(self, name, incidents=(), **status):
        status = dict(dict(time=self.NOON, xdp=None, servers=[]), **status)
        return notify.aligned(commands.answer(name, self.NOON, self.ZONE, list(incidents), status)).split("\n")

    def test_commands_about_attacks(self):
        self.assertEqual(self.ask("today"), ["<b>Атаки за сегодня</b>", "20.07 UTC+3", "", "✅ Атак не было"])
        self.assertEqual(self.ask("week"), ["<b>Атаки за 7 дней</b>", "14.07–20.07 UTC+3", "", "✅ Атак не было"])
        self.assertEqual(self.ask("last"), ["Записанных атак нет"])
        # Newest first, as the monitor keeps them. The day begins at midnight in UTC+3.
        incidents = [self.wave(.05, 3, 100, active=True), self.wave(1, 5, 700), self.wave(1.1, 5), self.wave(15.1, 20),
                     self.wave(15.5, 10), self.wave(24 * 6 + 15.1, 20, 900), self.wave(24 * 7 + 15, 20, 9000)]
        self.assertEqual(self.ask("today", incidents), [
            "<b>Атаки за сегодня</b>", "20.07 UTC+3", "", "Атак: <b>3</b>, всего 34 мин", "Пик: <b>700 Мбит/с</b>, 80 000 PPS",
            "Отброшено: <b>90,0%</b> пакетов", "Банов: 8", "",
            "<pre>Время              Мин  Мбит/с",
            "19.07 23:54–00:14   20     500",
            # Two waves with a break of a minute are one attack.
            "13:54–14:05         11     700",
            "14:57–сейчас         3     100</pre>"])
        self.assertEqual(self.ask("week", incidents), [
            "<b>Атаки за 7 дней</b>", "14.07–20.07 UTC+3", "", "Атак: <b>5</b>, всего 1 ч 4 мин", "Пик: <b>900 Мбит/с</b>, 80 000 PPS",
            "Отброшено: <b>90,0%</b> пакетов", "Банов: 12", "",
            "<pre>День      Атак  Мин  Мбит/с",
            "вт 14.07     1   20     900", "ср 15.07     —", "чт 16.07     —", "пт 17.07     —", "сб 18.07     —",
            "вс 19.07     2   30     500", "пн 20.07     2   14     700</pre>"])
        self.assertEqual(self.ask("last", incidents[1:]), [
            "<b>Последняя атака</b>", "20.07, 13:54–14:05 UTC+3, 11 мин, волн 2", "", "Пик: <b>700 Мбит/с</b>, 80 000 PPS",
            "В среднем: 80,0 Мбит/с", "Объём: 6,0 ГБ", "Отброшено: <b>90,0%</b> пакетов", "Банов: 4"])
        self.assertEqual(self.ask("last", incidents)[0], "⚠️ <b>Атака продолжается</b>")
        partial = self.ask("today", [self.wave(1, partial=True)])
        self.assertNotIn("Отброшено", str(partial))

    def test_many_attacks_fit_into_a_message(self):
        incidents = [self.wave(.1 * i, 1) for i in range(1, 101)]
        rows = self.ask("today", incidents)
        self.assertIn("Раньше ещё 70", rows)
        self.assertLess(len("\n".join(rows)), 4000)
        self.assertIn("последние 100 записей", rows[-1])
        self.assertIn("последние 100 записей", self.ask("week", incidents)[-1])
        # The oldest one is from before today: nothing is missing.
        self.assertNotIn("последние", str(self.ask("today", incidents[:-1] + [self.wave(20)])))

    def test_command_about_the_state(self):
        people = [dict(team="red", name="Secret"), dict(team="spectator", name="Secret")]
        def server(name, online=False, **extra):
            return dict(dict(name=name, online=online, control=None), **extra)
        servers = [server("FFA", True, players=people), server("CA", True, players=[]), server("Duel", seen=self.NOON - 120),
                   server("TDM", control=dict(state="exited", stopped=True)), server("CTF", control=dict(state="missing", stopped=True)),
                   server("Never"), server("Gone", seen=self.NOON - 90000), server("New", control=dict(state="running", busy="restart"))]
        xdp = {"pass": [2, 300], "drop": [30, 2700], "dry_run": False, "paused_until": self.NOON + 600}
        rows = self.ask("status", [self.wave(1)], xdp=xdp, servers=servers)
        self.assertEqual(rows, [
            "<b>Состояние</b>", "✅ Атаки нет", "", "Трафик: <b>32,0 Мбит/с</b>, 3 000 PPS", "Отброшено: 90,0% пакетов",
            "Фильтр на паузе до 15:10 UTC+3, новые баны не ставятся", "",
            "🟢 <b>FFA</b>: людей 2, из них зрителей 1", "🟢 <b>CA</b>: пусто", "🔴 <b>Duel</b>: не отвечает уже 2 мин",
            "⚪ <b>TDM</b>: остановлен", "🟡 <b>New</b>: перезапускается"])
        self.assertEqual(self.ask("status", [self.wave(.1, 6, active=True)]), [
            "<b>Состояние</b>", "⚠️ Атака с 14:54 UTC+3", "Пик: <b>500 Мбит/с</b>, 80 000 PPS", "", "Нет данных фильтра"])
        self.assertIn("Трафик: <b>2,0 Мбит/с</b>, 300 PPS", self.ask("status", xdp=dict(xdp, drop=None)))
        self.assertIn("не получает данные", self.ask("status", time=self.NOON - 60)[0])
        self.assertIn("только что запустилась", commands.answer("status", self.NOON, self.ZONE, [], {}))
        self.assertEqual(len(self.ask("help")), 2 + len(commands.COMMANDS))
        # With what the monitor really collects.
        t = time.time()
        (self.root / "eth0.json").write_text(json.dumps(sample(t)))
        self.panel.status = self.panel.collect(t)
        for name in commands.COMMANDS:
            self.assertTrue(self.panel.answer(name, self.ZONE), name)
        self.assertIn("Трафик: <b>32,0 Мбит/с</b>", self.panel.answer("status", self.ZONE))

    def test_time_of_the_daily_summary(self):
        path, bot = self.root / "digest.json", notify.Telegram("1:a", 5, digest="09:00")
        bot.zone = self.ZONE
        nine = self.NOON - 6 * 3600
        schedule = commands.Schedule(path)
        # Chosen at 08:00, 15:00 and 09:00:01: never at once for the time that has passed.
        self.assertIsNone(schedule.due(nine - 3600, bot))
        self.assertIsNone(schedule.due(nine - 1, bot))
        self.assertEqual(schedule.due(nine + .4, bot), nine)
        self.assertIsNone(schedule.due(nine + 1, bot))
        bot.digest = "14:00"
        self.assertIsNone(schedule.due(self.NOON, bot))
        bot.digest = "09:00"
        self.assertIsNone(schedule.due(self.NOON + 1, bot))
        # The panel restarts: one summary for a short absence, none for a long one, no repeats.
        self.assertIsNone(commands.Schedule(path).due(nine + 86400 - 1, bot))
        self.assertEqual(commands.Schedule(path).due(nine + 86400 + 1800, bot), nine + 86400)
        self.assertIsNone(commands.Schedule(path).due(nine + 86400 + 1801, bot))
        self.assertIsNone(commands.Schedule(path).due(nine + 2 * 86400 + commands.MISSED, bot))
        self.assertEqual(commands.Schedule(path).due(nine + 3 * 86400, bot), nine + 3 * 86400)
        # Off and on again with the same time.
        schedule = commands.Schedule(path)
        self.assertIsNone(schedule.due(nine + 4 * 86400 - 60, None))
        self.assertIsNone(schedule.due(nine + 4 * 86400 + 60, bot))
        self.assertEqual(schedule.due(nine + 5 * 86400, bot), nine + 5 * 86400)
        path.write_text("[]")
        self.assertIsNone(commands.Schedule(path).due(self.NOON, bot))

    def test_daily_summary(self):
        bot = notify.Telegram("1:a", 5, digest="15:00")
        bot.zone = self.ZONE
        panel = self.panel = monitor.Monitor("eth0", self.detector, telegram=bot)
        panel.incidents = [self.wave(-.01), self.wave(1, 5), self.wave(24.1, 20), self.wave(30)]
        panel.daily(self.NOON - 60)
        # Without the databases there is still something to tell.
        with self.assertLogs(level="ERROR"):
            panel.daily(self.NOON)
        self.assertEqual(notify.aligned(bot.queue.get_nowait()[1]).split("\n"), [
            "📊 <b>Сводка за сутки</b>", "19.07 15:00–20.07 15:00 UTC+3", "", "Атак: <b>2</b>, всего 25 мин",
            "Пик: <b>500 Мбит/с</b>, 80 000 PPS", "Отброшено: <b>90,0%</b> пакетов", "Банов: 4", "",
            "<pre>Время              Мин  Мбит/с", "19.07 14:54–15:14   20     500", "14:00–14:05          5     500</pre>"])

        minutes, journal = history.History(panel.minutes_path), health.Health(panel.health_path)
        self.addCleanup(minutes.db.close)
        self.addCleanup(journal.db.close)
        with minutes.db:
            for hours, online in ((25, 20), (17, 18), (3, 7), (-1, 30)):
                minutes.db.execute("INSERT INTO minutes(ts, online) VALUES (?, ?)", (self.NOON - hours * 3600, online))
        with journal.db:
            for i, (kind, reason, hours) in enumerate([("disconnect", "timeout", 1), ("disconnect", "lost", 2), ("gap", None, 3),
                                                       ("disconnect", "quit", 1), ("disconnect", "timeout", 25)]):
                stamp = self.NOON - hours * 3600
                journal.db.execute("INSERT INTO events(id,kind,start,end,port,reason,name) VALUES(?,?,?,?,27960,?,'Nick')",
                                   (str(i), kind, stamp, stamp, reason))
        panel.incidents = []
        panel.schedule.sent = 0
        panel.daily(self.NOON)
        panel.daily(self.NOON + 1)
        self.assertEqual(bot.queue.get_nowait()[1].split("\n"), [
            "📊 <b>Сводка за сутки</b>", "19.07 15:00–20.07 15:00 UTC+3", "", "✅ Атак не было", "", "Больше всего игроков: <b>18</b> в 22:00",
            "Потерь связи: 2", "Серверы замолкали при игроках: 1"])
        self.assertTrue(bot.queue.empty())
        # Lost connections of each attack, the journal knows nothing about the oldest one.
        panel.incidents = [self.wave(1, 5), self.wave(2, 5), self.wave(3, 5)]
        panel.schedule.sent = 0
        gone = {self.NOON - 3600: (12, 3), self.NOON - 7200: (0, 1)}
        with patch.object(panel, "gone", side_effect=lambda start, end: gone.get(start)):
            panel.daily(self.NOON)
        rows = ["<pre>Время        Мин  Мбит/с  Потери связи", "12:00–12:05    5     500             —",
                "13:00–13:05    5     500             0", "14:00–14:05    5     500            12</pre>"]
        self.assertEqual(notify.aligned(bot.queue.get_nowait()[1]).split("\n")[8:12], rows)
        status = dict(time=self.NOON, xdp=None, servers=[])
        today = commands.answer("today", self.NOON, self.ZONE, panel.incidents, status, lambda start, end: gone.get(start))
        self.assertEqual(notify.aligned(today).split("\n")[8:], rows)
        quiet = commands.digest(self.NOON, self.ZONE, [], (0, self.NOON), (0, 0)).split("\n")
        self.assertEqual(quiet[3:], ["✅ Атак не было", "", "Игроков не было", "Потерь связи не было"])

    def test_messages_to_the_players(self):
        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "monitoring.py"
        spec = importlib.util.spec_from_file_location("monitoring", path)
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, minqlx=SimpleNamespace(Plugin=type("Plugin", (), dict(add_hook=lambda *args: None)))):
            spec.loader.exec_module(mod)
        mod.DIRECTORY, t, chat, plugins = self.root, time.time(), [], {}
        for port in (27960, 27961):
            with patch.dict(os.environ, NET_PORT=str(port), MONITORING="1"), patch.object(mod.time, "time", lambda: t - 5):
                plugins[port] = plugin = mod.monitoring()
            plugin.msg = lambda text, port=port: chat.append((port, text))
            plugin.center_print = lambda text, port=port: chat.append((port, "center", text))
        def publish(now, old=()):
            for port, plugin in plugins.items():
                (self.root / f"{port}.json").write_text(json.dumps(dict(
                    time=now, rx=0, tx=0, players=[], **({} if port in old else dict(heard=plugin.heard)))))
            self.panel.status = self.panel.collect(now)
        def hear(now):
            with patch.object(mod.time, "time", lambda: now):
                for plugin in plugins.values():
                    plugin.announce()
            said = chat[:]
            chat.clear()
            return said
        app, statuses = monitor.application(self.panel, b"example-password"), []
        def post(now=t, **changes):
            header = changes.pop("header", "message")
            body = json.dumps({**dict(text="^3Перезагрузка ^7через 5 минут", center=False, ports=[27960]), **changes}).encode()
            env = dict(PATH_INFO="/message", QUERY_STRING="", REQUEST_METHOD="POST", HTTP_X_PANEL=header,
                       CONTENT_LENGTH=str(len(body)), HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode())
            env["wsgi.input"] = io.BytesIO(body)
            with patch.object(monitor.time, "time", lambda: now):
                app(env, lambda status, headers: statuses.append(status[:3]))
            return statuses[-1]
        publish(t, old=[27961])
        self.assertEqual(hear(t), [])
        for wrong in (dict(text=" "), dict(text="a\nb"), dict(text='say "hi"'), dict(text="x" * 201), dict(text=5),
                      dict(center=1), dict(ports=[]), dict(ports=[True]), dict(ports="27960"), dict(extra=1)):
            self.assertEqual(post(**wrong), "400", wrong)
        self.assertEqual((post(header="server"), post(ports=[27961]), post(ports=[27960, 27962])), ("403", "404", "404"))
        self.assertFalse((self.root / "message.state").exists())
        publish(t + 1)
        # Two of them in the same moment, each is said once and in its order.
        long = "^1Сервер перезагрузится через минуту. ^7Возвращайтесь через пару минут!"
        self.assertEqual((post(), post(text=long, center=True, ports=[27961, 27960])), ("204", "204"))
        said = hear(t + 2)
        self.assertEqual([s for s in said if len(s) == 2], [(27960, "^3Перезагрузка ^7через 5 минут"), (27960, long), (27961, long)])
        # The color goes on in the next line, and a Cyrillic letter takes two bytes of the 50.
        self.assertEqual([s[2] for s in said if len(s) == 3], [
            "^1Сервер перезагрузится\n^1через минуту.\n^7Возвращайтесь через пару\n^7минут!"] * 2)
        for text in ("^3На сервере идут технические работы, возможны лаги.", "^2" + "ж" * 90, "x" * 200,
                     "a " * 100, "^1" * 100, "^" * 200, "я" * 24 + "^5" + "ю" * 30):
            lines = mod.centered(text).split("\n")
            self.assertLessEqual(max(len(line.encode()) for line in lines), 50, text)
            plain = lambda value: re.sub(r"\^[0-7]|\s", "", value)
            self.assertEqual(plain("".join(lines)), plain(text))
        self.assertEqual(mod.centered("^3На сервере идут технические работы, возможны лаги."),
                         "^3На сервере идут\n^3технические работы,\n^3возможны лаги.")
        self.assertEqual(hear(t + 4), [])
        publish(t + 4)
        self.assertEqual({s["heard"] for s in self.panel.status["servers"] if s["online"]}, {int(t * 1000) + 1})
        # A game that was silent for long does not say what is out of date.
        self.assertEqual(post(t + 5), "204")
        self.assertEqual(hear(t + 60), [])
        publish(t + 6)
        rows = health.timeline(self.panel.health_path, t + 60, 1, "server", 0)["rows"]
        self.assertEqual([(r["port"], json.loads(r["reason"])[2:]) for r in rows][1:],
                         [(None, [long, [27960, 27961]]), (27960, ["^3Перезагрузка ^7через 5 минут", [27960]])])
        self.assertEqual(self.panel.said, [])

    def test_commands_are_taken_from_the_chat_only(self):
        t = time.time()
        def ask(text, chat=dict(id=-100, title="Админы"), age=0, bot=notify.Telegram("1:a", -100), **extra):
            return commands.requested(dict(text=text, chat=chat, date=t - age, **extra), bot, "QL_bot")
        for text, expected in (("/today", "today"), (" /Week@ql_BOT ", "week"), ("/start", "start"), ("/help", "help"),
                               ("/today@other_bot", None), ("/start 0a1b2c3d", None), ("/other", None), ("today", None), ("", None)):
            self.assertEqual(ask(text), expected, text)
        self.assertIsNone(ask("/today", dict(id=5, first_name="Stranger")))
        self.assertIsNone(ask("/today", age=600))
        self.assertIsNone(ask("/today", is_topic_message=True, message_thread_id=7))
        self.assertIsNone(commands.requested({}, notify.Telegram("1:a", -100), "ql_bot"))
        topic = notify.Telegram("1:a", -100, topic=7)
        self.assertIsNone(ask("/today", bot=topic))
        self.assertEqual(ask("/today", bot=topic, is_topic_message=True, message_thread_id=7), "today")
        self.assertEqual(ask("/today", dict(id=-100, username="Admins"), bot=notify.Telegram("1:a", "@admins")), "today")

    def test_listening_to_commands(self):
        bot, calls, waits, paused = notify.Telegram("1:a", 5, zone="UTC"), [], [], [False]
        def message(number, text, chat=5):
            return dict(update_id=number, message=dict(text=text, chat=dict(id=chat), date=time.time()))
        answers = [[message(1, "/today"), message(2, "/status", 6), dict(update_id=3), message(4, "/broken"), message(5, "/last")],
                   notify.Rejected("Conflict"), OSError("down"), [message(6, "/week")]]
        def call(method, **params):
            calls.append((method, params))
            if method != "getUpdates":
                return dict(username="ql_bot")
            result = answers.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        def wait(seconds):
            waits.append((seconds, bot.trouble))
            if not answers:
                bot.closed.set()
            elif not bot.commands:
                bot.commands = True
        def answer(name, zone):
            if name == "last":
                raise KeyError(name)
            if name == "week":
                bot.commands = False
            return name + str(zone)
        def poll(**params):
            return call("getUpdates", **params)
        with patch.object(bot, "call", call), patch.object(bot, "poll", poll), patch.object(bot.closed, "wait", wait), self.assertLogs(level="WARNING") as logs:
            commands.listen(bot, lambda: paused[0], answer)
        self.assertEqual([bot.queue.get_nowait()[1] for _ in range(bot.queue.qsize())], ["todayUTC", "weekUTC"])
        self.assertEqual(waits, [(5, "Conflict"), (10, "down"), (1, None)])
        self.assertEqual([params.get("offset") for method, params in calls if method == "getUpdates"], [None, 6, 6, 6])
        # The menu of the chat comes and goes with the setting.
        self.assertEqual([method for method, _ in calls if method != "getUpdates"], ["getMe", "setMyCommands", "deleteMyCommands"])
        self.assertEqual(len(logs.output), 3)

        # A new bot may have the same token, its code must not get lost.
        bot, calls[:], paused[0] = notify.Telegram("1:a", 5), [], True
        with patch.object(bot, "call", call), patch.object(bot, "poll", poll), patch.object(bot.closed, "wait", lambda seconds: bot.closed.set()):
            commands.listen(bot, lambda: paused[0], answer)
        self.assertEqual(calls, [])

    def test_waiting_for_commands_keeps_the_connection(self):
        answers, asked = [], []
        class Server(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                asked.append((self.client_address[1], self.path, request))
                code, body = answers.pop(0)
                body = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                # Without a warning, as Telegram may do.
                self.close_connection = code == 200 and not answers
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        bot = notify.Telegram("1:SECRET", 5)
        self.addCleanup(bot.hang_up)
        change = patch.object(notify, "HTTPSConnection", lambda host, timeout: HTTPConnection("127.0.0.1", server.server_port, timeout=5))
        change.start()
        self.addCleanup(change.stop)
        answers += [(200, dict(result=[1])), (409, dict(description="Conflict")), (429, dict(parameters=dict(retry_after=7))),
                    (200, dict(result=[]))]
        self.assertEqual(bot.poll(offset=3), [1])
        with self.assertRaisesRegex(notify.Rejected, "Conflict"):
            bot.poll()
        with self.assertRaises(OSError) as slow:
            bot.poll()
        self.assertEqual(slow.exception.delay, 7)
        self.assertEqual(bot.poll(), [])
        self.assertEqual(len({port for port, _, _ in asked}), 1)
        self.assertEqual(asked[0][1:], ("/bot1:SECRET/getUpdates", dict(offset=3, timeout=notify.POLL)))
        # Closed by the server meanwhile: connects again without a word.
        time.sleep(.05)
        answers.append((200, dict(result=[2])))
        self.assertEqual(bot.poll(), [2])
        self.assertEqual(len({port for port, _, _ in asked}), 2)
        # A server that cannot be reached is a failure.
        bot.hang_up()
        with patch.object(notify, "HTTPSConnection", side_effect=ConnectionRefusedError("refused")) as connect:
            self.assertRaises(ConnectionRefusedError, bot.poll)
        self.assertEqual((connect.call_count, bot.line), (1, None))

    def test_collect_sends_notifications(self):
        bot = notify.Telegram("1:a", 5)
        panel = monitor.Monitor("eth0", self.detector, telegram=bot)
        self.panel = panel
        t = time.time()
        for i in range(3):
            (self.root / "eth0.json").write_text(json.dumps(sample(t+i)))
            data = panel.collect(t+i)
        self.assertTrue(data["telegram"])
        self.assertIn("DDoS-атака", bot.queue.get_nowait()[1])
        self.assertTrue(bot.queue.empty())

    def test_detector(self):
        d = self.detector
        d.add(sample(1))
        d.add(sample(2, (0, 0)))
        self.assertIsNone(d.current)
        for i in range(3, 6):
            d.add(sample(i, (1, 20000)))
        self.assertTrue(d.current["confirmed"])
        self.assertEqual(d.current["peak_mbps"], 3)
        self.assertEqual(d.current["dropped"], 60000)
        d.add(sample(6, (0, 0)))
        d.add(sample(16, (0, 0)))
        self.assertIsNone(d.current)
        self.assertNotIn("192.0.2", self.archive.read_text())
        self.assertEqual(monitor.Detector(20, 20000, self.archive).events[0]["peak_pps"], 20300)

    def test_stale_and_duplicate_snapshots(self):
        t = time.time()
        player = dict(steam="76561198000000000", ip="192.0.2.1", team="free", ping=33)
        game = dict(time=t, players=[player], rx=1000, tx=2000)
        (self.root / "27960.json").write_text(json.dumps(game))
        (self.root / "eth0.json").write_text(json.dumps(sample(t)))
        for _ in range(3):
            data = self.panel.collect(t)
        self.assertFalse(data["alert"]["confirmed"])
        self.assertEqual(data["servers"][0]["players"][0]["kbps"], 125)
        self.assertNotIn("sources", data["xdp"])
        self.assertEqual(len(self.panel.history), 1)
        data = self.panel.collect(t+11)
        self.assertFalse(data["servers"][0]["online"])
        self.assertEqual((data["servers"][0]["seen"], data["servers"][0]["left"]), (t, 1))
        self.assertNotIn("seen", data["servers"][1])
        self.assertIsNone(data["xdp"])
        self.assertIsNone(data["alert"])

    def test_missing_drop_and_http(self):
        t = time.time()
        (self.root / "eth0.json").write_text(json.dumps(sample(t, None)))
        self.panel.status = self.panel.collect(t)
        app = monitor.application(self.panel, b"example-password")
        statuses = []
        def start(status, headers):
            statuses.append(status)
        env = dict(PATH_INFO="/api", QUERY_STRING="5m&pps")
        app(env, start)
        self.assertEqual(statuses[-1], "401 Unauthorized")
        env["HTTP_AUTHORIZATION"] = "Basic " + base64.b64encode(b"admin:example-password").decode()
        body = app(env, start)[0]
        self.assertEqual(statuses[-1], "200 OK")
        self.assertEqual(json.loads(body)["points"][0], [t, None, 300, None])
        env["QUERY_STRING"] = "7d&pps"
        self.assertEqual(json.loads(app(env, start)[0])["points"], [])
        for path, query, status in [("/history", "7d&pps", "200 OK"), ("/history", "2h&pps", "400 Bad Request"),
                                    ("/history", "7d&ts", "400 Bad Request"),
                                    ("/history", f"{int(t)-900}-{int(t)}&mbps", "200 OK"),
                                    ("/history", f"{int(t)}-{int(t)-900}&mbps", "400 Bad Request"),
                                    ("/history", f"1000000000-{int(t)}&mbps", "400 Bad Request"),
                                    ("/events", "24&problems&0", "200 OK"), ("/events", "24&x&0", "400 Bad Request"),
                                    ("/chart.js", "", "200 OK"), ("/statistics.js", "", "200 OK"), ("/favicon.svg", "", "200 OK")]:
            app(dict(env, PATH_INFO=path, QUERY_STRING=query), start)
            self.assertEqual(statuses[-1], status, (path, query))

    def test_unique_across_days_servers_and_names(self):
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        t = 20000 * 86400 + 100
        def visit(day, port, name, ip, ping):
            for delta in (0, 3):
                player = dict(steam="76561198000000000", ip=ip, name=name, team="free", ping=ping)
                game = dict(port=port, time=t+day*86400+delta, online=True, players=[player])
                g.observe([game], lambda addr: ("PL", "Warsaw", 52, 21) if addr=="B"
                          else ("DE", "Berlin", 52, 13))
        visit(0, 27960, "Before", "A", 40)
        visit(1, 27961, "After", "B", 60)
        now = t + 86410
        g.flush(now, lambda ip: ("??", "", None, None))
        all_players = g.report(g.db, now, 0, 730)["players"]
        self.assertEqual(len(all_players), 1)
        overview = g.report(g.db, now, 0, 730)
        by_city = {point[1]: roster for point, roster in zip(overview["cities"], overview["rosters"])}
        self.assertEqual(by_city["Berlin"], [(all_players[0][0], 1, 3, 40)])
        self.assertEqual(by_city["Warsaw"], [(all_players[0][0], 1, 3, 60)])
        self.assertEqual(len(g.report(g.db, now, 1, 730)["rosters"]), 1)
        self.assertEqual(all_players[0][1:], ("After", 2, 6, 50, 20001, "Warsaw, PL"))
        today = g.report(g.db, now, 1, 730)["players"][0]
        self.assertEqual(today[0], all_players[0][0])
        self.assertEqual(today[1:5], ("After", 1, 3, 60))
        g.flush(now+731*86400, lambda ip: None)
        self.assertEqual(g.db.execute("SELECT count(*) FROM player_names").fetchone()[0], 0)

    def test_trends(self):
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        today = int(time.time() // 86400)
        now = today * 86400 + 50000
        empty = g.trends(g.db, now, 7, 730)
        self.assertEqual((empty["first"], empty["daily"], empty["busiest"], empty["average"]), (None, [], None, 0))

        def play(ago, player, city="Berlin", hours=1):
            with g.db:
                g.db.execute("INSERT INTO plays VALUES (?,?,'DE',?,52,13,?,?,?)",
                             (today - ago, player, city, hours * 3600, hours * 3600 * 40, hours * 3600))
        play(9, b"a")
        play(9, b"b")
        # Two cities on one day are still one player.
        play(2, b"a")
        play(2, b"a", "Hamburg")
        play(2, b"c", hours=2)
        play(0, b"c")
        week = g.trends(g.db, now, 7, 730)
        self.assertEqual((week["first"], week["start"], week["step"]), (today - 9, today - 6, 1))
        self.assertEqual(week["daily"], [(today - 2, 2, 1, 4 * 3600, 40), (today, 1, 0, 3600, 40)])
        self.assertEqual((week["busiest"], round(week["average"] * 7)), ((2, today - 2), 3))
        # Nobody is new on the first day of the records, a longer period starts with it.
        month = g.trends(g.db, now, 30, 730)
        self.assertEqual((month["start"], month["daily"][0]), (today - 9, (today - 9, 2, 0, 7200, 40)))
        # Weeks from Monday replace the days of a long period, and count a player once.
        play(200, b"a")
        year = g.trends(g.db, now, 365, 730)
        self.assertEqual(year["step"], 7)
        self.assertTrue(all(datetime.fromtimestamp(day * 86400, timezone.utc).weekday() == 0
                            for day, *_ in year["daily"]))
        self.assertEqual(sum(d[2] for d in year["daily"]), 2)
        self.assertEqual(sum(d[3] for d in year["daily"]), 8 * 3600)

        # The panel adds the hours from the other file and does without it.
        with g.db:
            g.db.execute("INSERT INTO sessions VALUES (?,?,27960,?,600,0,0)", (b"a", now - 600, now))
        self.panel.available = True
        self.panel.minutes_path = self.root / "none.db"
        with self.assertLogs(level="ERROR"):
            report = json.loads(self.panel.report("7"))
        self.assertIsNone(report["activity"])
        self.assertEqual(report["trends"]["sessions"], [[27960, 1, 1, 600]])
        self.panel.minutes_path = self.root / "minutes.db"
        minutes = history.History(self.panel.minutes_path)
        self.addCleanup(minutes.db.close)
        hour = today * 24
        for ts, online in ((hour * 3600, 2), (hour * 3600 + 60, 5), (hour * 3600 + 7200, None), ((hour - 24 * 20) * 3600, 9)):
            minutes.db.execute("INSERT INTO minutes(ts, online) VALUES (?,?)", (ts, online))
        minutes.db.commit()
        self.panel.reports.clear()
        activity = json.loads(self.panel.report("7"))["activity"]
        self.assertEqual((activity["peak"], activity["hours"]), ([5, hour * 3600 + 60], [[hour, 3.5, 2]]))

    def test_player_card(self):
        now = time.time()
        steam, other = "76561198000000001", "76561198000000002"
        def server(port, t, *players, disconnects=()):
            return dict(port=port, time=t, online=True, disconnects=list(disconnects),
                        players=[dict(steam=s, name=n, ip="A", team=team, ping=ping) for s, n, team, ping in players])
        lookup = lambda ip: ("DE", "Berlin", 52, 13)
        g = geography.Geography(self.panel.path)
        me = steam, "Me", "free", 40
        # Two games on one server with a pause of 5 minutes, watching does not count.
        for t in (0, 5, 10, 310, 315):
            g.observe([server(27960, now-7200+t, me), server(27961, now-7200+t, (other, "Me", "free", 999))], lookup)
        g.observe([server(27960, now-7200+318, (steam, "Me", "spectator", 40))], lookup)
        g.flush(now-6000, lookup)
        g.db.close()
        # The restarted panel goes on with the session, a longer pause starts another.
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        for t in (320, 325, 2000, 2005):
            g.observe([server(27960, now-7200+t, me)], lookup)
            g.next_flush = 0
            g.flush(now-7200+t, lookup)
        card = g.card(g.db, steam, now)
        start = int(now-7200)
        self.assertEqual([(s[0]-start, s[2], round(s[3]), s[4] and round(s[4])) for s in card["sessions"]],
                         [(2000, 27960, 5, 40), (0, 27960, 20, 40)])
        self.assertEqual([(s[0], s[1], round(s[2])) for s in card["servers"]], [(27960, 2, 25)])
        self.assertEqual((card["name"], card["steam"], round(card["seconds"]), round(card["ping"])), ("Me", steam, 25, 40))
        self.assertEqual([(c[0], c[1], round(c[3])) for c in card["cities"]], [("Berlin", "DE", 25)])
        self.assertIsNone(g.card(g.db, other, now)["ping"])
        self.assertIsNone(g.card(g.db, "76561198000000003", now))
        g.flush(now+731*86400, lookup)
        self.assertEqual(g.db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)

    def test_departures_belong_to_accounts(self):
        t = time.time()
        # A journal made before the panel had player cards.
        db = health.sqlite3.connect(self.panel.health_path)
        with db:
            db.execute("""CREATE TABLE events(id TEXT PRIMARY KEY, kind TEXT, start REAL, end REAL, peak_at REAL,
                port INTEGER, name TEXT, reason TEXT, host REAL, core REAL, players INTEGER)""")
        db.close()
        h = health.Health(self.panel.health_path)
        self.addCleanup(h.db.close)
        def server(offset, players, *left):
            return [dict(port=27960, online=True, time=t+offset, players=[dict(steam=s, name=n) for s, n in players],
                         disconnects=[dict(id=i, time=t+offset-1, name=n, reason=r) for i, n, r in left])]
        h.update(t, server(0, [("1", "Solo"), ("2", "Twin"), ("3", "Twin")]))
        h.update(t+3, server(3, [("3", "Twin")], (1, "Solo", "timeout"), (2, "Twin", "quit"), (3, "Stranger", "quit")))
        self.assertEqual([d[2] for d in health.departures(self.panel.health_path, "1")], ["timeout"])
        self.assertEqual(health.departures(self.panel.health_path, "2"), [])
        rows = health.timeline(self.panel.health_path, t+3, 1, "disconnect", 0)["rows"]
        self.assertEqual({r["name"]: r["steam"] for r in rows}, {"Solo": "1", "Twin": None, "Stranger": None})

    def test_ping_before_a_timeout(self):
        t = 10000000
        h = health.Health(self.panel.health_path)
        self.addCleanup(h.db.close)
        def snapshot(offset, *players, left=()):
            h.update(t+offset, [dict(port=27960, online=True, time=t+offset, players=[
                dict(steam=s, name="n" + s, ping=ping) for s, ping in players], disconnects=[
                dict(id=n, time=t+offset-1, name=n, reason="timeout") for n in left])])
        # A jump more than a minute before the silence is left out, one in that minute is not.
        for i in range(30):
            snapshot(3*i, ("1", {2: 500, 20: 210}.get(i, 40)), ("2", 60), ("3", 999))
        for i in range(30, 43):
            snapshot(3*i, ("1", 999), ("2", 60), ("3", 999))
        snapshot(129, ("2", 60), left=("n1", "n3", "gone"))
        rows = {r["name"]: (r["ping"], r["ping_max"], r["silent"]) for r in
                health.timeline(self.panel.health_path, t+130, 1, "disconnect", 0)["rows"]}
        self.assertEqual(rows, {"n1": (40, 210, 41), "n3": (None,)*3, "gone": (None,)*3})
        marks = health.marks(self.panel.health_path, t, t+130, [])
        self.assertIn((40, 210, 41), [tuple(m[7:]) for m in marks["lost"]])
        snapshot(300)
        self.assertEqual(h.pings, {27960: {}})

    def test_card_and_rating_over_http(self):
        app = monitor.application(self.panel, b"example-password")
        statuses = []
        def get(path, query, **extra):
            env = dict(PATH_INFO=path, QUERY_STRING=query, HTTP_AUTHORIZATION="Basic " +
                       base64.b64encode(b"admin:example-password").decode(), **extra)
            body = app(env, lambda status, headers: statuses.append(status[:3]))[0]
            return statuses[-1], body
        steam = "76561198000000001"
        self.assertEqual(get("/player", steam)[0], "503")
        geography.Geography(self.panel.path).db.close()
        self.panel.available = True
        self.assertEqual([get("/player", q)[0] for q in (steam, "ABCDEF012345", "x", steam + "0", "")],
                         ["404", "404", "400", "400", "400"])
        answer = dict(players=[dict(steamid=steam, duel=dict(games=0, elo=900), ca=dict(games=3, elo=950),
                                    ffa=dict(games=70, elo=1648))])
        calls = []
        def urlopen(request, timeout):
            calls.append(request.full_url)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())
        with patch.object(monitor, "urlopen", urlopen), self.assertLogs(level="WARNING"):
            for _ in range(2):
                status, body = get("/rating", steam)
                self.assertEqual((status, json.loads(body)["modes"]), ("200", [["ffa", 1648, 70], ["ca", 950, 3]]))
            self.assertEqual(calls, ["https://qlstats.net/elo/" + steam])
            self.assertEqual(get("/rating", steam, HTTP_SEC_FETCH_SITE="cross-site")[0], "403")
            self.assertEqual(get("/rating", "../x")[0], "400")
            for answer in (URLError("down"), dict(error=1), [], None):
                self.assertEqual(get("/rating", "76561198000000002")[0], "502")

    def test_steam_id_replaces_code_of_older_database(self):
        db = geography.sqlite3.connect(self.panel.path)
        player = dict(steam="76561198000000000", ip="A", name="Old", team="free", ping=40)
        with db:
            db.execute("CREATE TABLE secret (key BLOB)")
            db.execute("INSERT INTO secret VALUES (?)", (b"k" * 32,))
            db.execute("""CREATE TABLE player_names (
                player BLOB PRIMARY KEY, name TEXT NOT NULL, seen REAL NOT NULL) WITHOUT ROWID""")
            digest = geography.hashlib.blake2b(player["steam"].encode(), key=b"k" * 32, digest_size=16).digest()
            db.execute("INSERT INTO player_names VALUES (?,?,?)", (digest, "Old", 5))
        db.close()
        lookup = lambda ip: ("DE", "Berlin", 52, 13)
        t = 20000 * 86400 + 100
        geography.Geography(self.panel.path).db.close()
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        with g.db:
            g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                         (20000, digest, "DE", "Berlin", 52, 13, 10, 400, 10))
        report = g.report(g.db, t, 0, 730)
        code = digest.hex()[:12].upper()
        self.assertEqual((report["players"][0][:2], report["rosters"][0][0][0]), ((code, "Old"), code))
        # Back without a name: the ID appears, the last known name stays.
        for delta in (0, 3):
            g.observe([dict(port=27960, time=t+delta, online=True, players=[dict(player, name="")])], lookup)
        g.flush(t+3, lookup)
        report = g.report(g.db, t, 0, 730)
        self.assertEqual(report["players"][0][:4], (player["steam"], "Old", 1, 13))
        self.assertEqual(report["rosters"][0][0][0], player["steam"])

    def test_moved_city_is_one_marker(self):
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        with g.db:
            for day, player, city, lat, lon, seconds in [
                    (100, b"a", "Berlin", 52.5, 13.4, 100), (101, b"a", "Berlin", 52.6, 13.3, 300),
                    (100, b"b", "Berlin", 52.5, 13.4, 500), (101, b"a", "Neustadt", 49.4, 8.1, 10),
                    (101, b"b", "Neustadt", 54.1, 10.8, 20)]:
                g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                             (day, player, "DE", city, lat, lon, seconds, seconds*40, seconds))
        report = g.report(g.db, 101*86400, 0, 730)
        # The latest coordinates win, namesakes far apart stay separate.
        self.assertEqual(report["cities"], [("DE", "Berlin", 52.6, 13.3, 2, 900, 40),
                                            ("DE", "Neustadt", 54.1, 10.8, 1, 20, 40),
                                            ("DE", "Neustadt", 49.4, 8.1, 1, 10, 40)])
        a, b = (player.hex().upper() for player in (b"a", b"b"))
        self.assertEqual(report["rosters"][0], [(b, 1, 500, 40), (a, 2, 400, 40)])

    def test_statistics_csv(self):
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        now = time.time()
        day = int(now//86400)
        with g.db:
            for i in range(6):
                player = f"private-{i}".encode()
                g.db.execute("INSERT INTO player_names VALUES(?,?,?,?)",
                             (player, "HiddenNick", now, f"7656119800000000{i}"))
                g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                             (day, player, "DE", "=Big;City", 52, 13, 3600, (i+1)*36000, 3600))
                g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                             (day-1, player, "FR", "Paris", 49, 2, 3600, 72000, 3600))
                if i < 5:
                    g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                                 (day, player, "PL", "Warsaw", 52, 21, 20, 200 if i else 0, 10 if i else 0))
            g.db.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?)",
                         (day, b"private-1", "XX", "Rare", 5, 6, 60, 0, 0))
        app = monitor.application(self.panel, b"example-password")
        self.panel.available = True
        env = dict(PATH_INFO="/statistics.csv", QUERY_STRING="1")
        statuses = []
        def start(status, headers):
            statuses.append((status, dict(headers)))
        app(env, start)
        self.assertEqual(statuses[-1][0], "401 Unauthorized")
        env["HTTP_AUTHORIZATION"] = "Basic " + base64.b64encode(b"admin:example-password").decode()
        text = app(env, start)[0].decode("utf-8-sig")
        self.assertIn("attachment", statuses[-1][1]["Content-Disposition"])
        for value in ("private-", "HiddenNick", "76561198", "Rare", "XX", "Paris", b"private-1".hex()[:12].upper()):
            self.assertNotIn(value, text)
        rows = list(csv.reader(io.StringIO(text), delimiter=";"))[1:]
        self.assertTrue(all(int(row[3]) >= 5 for row in rows))
        groups = {r[2]: r for r in rows}
        self.assertEqual(groups["Все локации"][3], "6")
        self.assertEqual(groups["'=Big;City, DE"][5:], ["6", "35", "35", "60"])
        self.assertEqual(groups["Warsaw, PL"][5:], [""] * 4)
        env["QUERY_STRING"] = "1&en"
        text = app(env, start)[0].decode("utf-8-sig")
        self.assertNotRegex(text, "[А-Яа-яЁё]")
        english = {r[2]: r for r in csv.reader(io.StringIO(text))}
        self.assertEqual(english["All locations"][1:4], ["All players", "All locations", "6"])
        self.assertEqual(english["All locations"][4], groups["Все локации"][4].replace(",", "."))
        self.assertEqual(len(english), len(rows) + 1)
        env["QUERY_STRING"] = "7"
        self.assertIn(b"Paris", app(env, start)[0])

    def test_history(self):
        g = geography.Geography(self.panel.path)
        self.addCleanup(g.db.close)
        lookup = lambda ip: ("DE", "Berlin", 52.5, 13.4)
        t = int(time.time() // 86400) * 86400 + 100
        player = dict(steam="76561198000000000", ip="192.0.2.1", team="free", ping=33)
        game = dict(online=True, port=27960, players=[player, dict(player, steam="299", team="spectator")])
        for offset in (0, 3, 3, 6, 90, 93):
            game["time"] = t + offset
            g.observe([game], lookup)
        geography.DENIED.write_text(f"{t}\n192.0.2.5\n")
        geography.RULES.write_text('GEOBLOCK_COUNTRIES="\n ru de\n"')
        g.flush(t+93, lookup)
        g.flush(t+130, lookup)
        self.panel.available = True
        report = json.loads(self.panel.report("0"))
        self.assertEqual(len(report["players"]), 1)
        self.assertEqual(report["players"][0][:2], [player["steam"], None])
        self.assertEqual(report["days"], 730)
        self.assertEqual(report["countries"]["DE"], [1, 9, 33, 1])
        self.assertEqual(report["allowed"], ["RU", "DE"])
        for line, now, sampling in (("", t, None), ("GEOBLOCK_SAMPLE=0", t, None),
                                    ("GEOBLOCK_SAMPLE=1", t, True),
                                    ('GEOBLOCK_SAMPLE="1"', t + 150, False)):
            geography.RULES.write_text('GEOBLOCK_COUNTRIES="ru"\n' + line + "\n")
            self.assertIs(geography.Geography.report(g.db, now, 0, 730)["sampling"], sampling)
        geography.RULES.unlink()
        self.assertEqual(geography.policy(), (None, False))
        self.assertEqual(report["cities"][0][:4], ["DE", "Berlin", 52.5, 13.4])
        for file in self.root.glob("test.db*"):
            self.assertNotIn(b"192.0.2.", file.read_bytes())
        g.flush(t+731*86400, lookup)
        self.assertFalse(geography.Geography.report(g.db, t, 0, 730)["countries"])
