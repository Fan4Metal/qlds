"""Private Quake Live dashboard. Reads snapshots. The filter and the service that controls
the servers decide themselves which requests to accept."""
import base64
from collections import Counter, deque
from functools import lru_cache, partial
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
import math
import os
from pathlib import Path
from queue import SimpleQueue
import re
import socket
import sqlite3
import threading
import time
from urllib.request import Request, urlopen
from wsgiref.util import FileWrapper

import commands
from bootstrap import cached_city, maintain_city, password
from geography import Geography, locate, statistics_csv
from health import RETENTION, Health, departures, losses, marks, memory, timeline, troubles, usual_quits
import history
from notify import Alerts, Connection, GameNotice, Kicks, Messages
from plans import HOST, MINUTES, Plans

# The servers of compose.yml, until the control service tells which ones there are.
SERVERS = {27960: "FFA", 27961: "Instagib", 27962: "Duel", 27963: "TDM", 27964: "CTF", 27965: "CA"}
ROOT = Path(__file__).parent
PLAYERS = Path("/run/ql-players")
XDP = Path("/run/xdp-rate-monitor")
CONTROL = Path("/run/qlds-control")
ARCHIVE = Path("/data/incidents.json")
CONFIG = Path("/config")
# Made by the control service, with the names it gives them.
BACKUPS = Path("/backups")
BACKUP = re.compile(r"qlds-[0-9]{8}-[0-9]{6}\.tar\.gz")
QLSTATS = "https://qlstats.net/elo/"
SHORTEST_PASSWORD = 16
# Seconds that a page which is open has to learn the new password.
OLD_PASSWORD = 20
# A message to the players, in characters.
MESSAGE_LENGTH = 200
# A server loads the maps and joins Steam before its plugin reports for the first time.
STARTUP = 120


def read(path, limit=1 << 19):
    """The content of a JSON file, None if there is none or it is longer than the limit.
    The largest one of others is the snapshot of the filter with 10000 banned addresses."""
    try:
        with path.open("rb") as f:
            return json.loads(f.read(limit))
    except (OSError, ValueError):
        return None


def send(path, request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(1)
        client.sendto(request.encode(), str(path))


def fresh(sample, now, ttl):
    return (isinstance(sample, dict) and isinstance(sample.get("time"), (float, int))
            and -1 <= now - sample["time"] <= ttl)


def download_rate():
    """Bytes per second for our own downloads, so that the filter does not ban their
    source: half of what it allows one address. None without a filter."""
    paths = list(XDP.glob("*.json"))
    if not paths:
        return None
    limits = [1_000_000]
    for path in paths:
        # An older filter does not tell its settings, assume the strict ones from its guide.
        settings = (read(path) or {}).get("settings") or {}
        limits.append(settings.get("smart_ban_min_mbps", .25) * 125000 / 2)
        limits.append(settings.get("smart_ban_min_pps", 350) * 1000 / 2)
    return min(limit for limit in limits if limit > 0)


# What only the report about an attack needs.
DETAILS = ("series", "cities", "city_count")
POINTS = 240


def brief(event):
    return {key: value for key, value in event.items() if key not in DETAILS}


def trace(event, sample):
    """Add a tick to the course of an attack: [slot, PASS and DROP in Mbps, the same in PPS].
    A slot keeps its highest tick and gets twice as long when there are too many."""
    series, drop = event["series"], sample["drop"] or (None, None)
    points = series["points"]
    def put(point):
        if points and points[-1][0] == point[0]:
            if point[1] + (point[2] or 0) > points[-1][1] + (points[-1][2] or 0):
                points[-1] = point
        else:
            points.append(point)
    values = [None if v is None else round(v, digits) for i, digits in ((0, 2), (1, 0))
              for v in (sample["pass"][i], drop[i])]
    put([max(0, int((sample["time"] - event["start"]) // series["step"])), *values])
    if len(points) > POINTS:
        old, points = points, []
        for slot, *rest in old:
            put([slot // 2, *rest])
        event["series"] = dict(step=series["step"] * 2, points=points)


class Detector:
    """Hysteresis on aggregate rates, independent of automatic ban decisions."""
    def __init__(self, mbps, pps, archive):
        if not all(math.isfinite(x) and x > 0 for x in (mbps, pps)):
            raise ValueError("Both alert thresholds must be positive")
        self.mbps, self.pps, self.archive = mbps, pps, archive
        # A hundred long attacks take a few megabytes.
        events = read(archive, 1 << 25)
        if not isinstance(events, list):
            events = []
            if archive.exists():
                # The next attack would overwrite it.
                kept = archive.with_suffix(".damaged")
                logging.error("Cannot read the incidents, the file is kept as %s", kept)
                archive.replace(kept)
        self.events = deque(events, maxlen=100)
        # An attack that goes on while the panel restarts is still the same one.
        self.draft = archive.with_name("attack.json")
        self.drafted = 0
        event = read(self.draft)
        self.current = event if isinstance(event, dict) and event.get("confirmed") else None
        self.hot = 3 if self.current else 0
        self.quiet_since = None

    @staticmethod
    def store(path, data):
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            logging.exception("Cannot save incidents")

    def finish(self, interrupted=False):
        event, self.current = self.current, None
        self.hot = 0
        self.quiet_since = None
        if event and event["confirmed"]:
            event["interrupted"] = interrupted
            self.events.appendleft(event)
            self.store(self.archive, list(self.events))
            self.draft.unlink(missing_ok=True)

    def add(self, sample):
        t = sample["time"]
        dt = sample["elapsed"]
        # The panel was off for too long to know what happened meanwhile.
        if self.current and t - self.current["end"] > 60:
            self.finish(interrupted=True)
        mbps, pps = sample["pass"]
        drops = sample["drop"]
        if drops is not None:
            mbps += drops[0]
            pps += drops[1]
        hot = mbps >= self.mbps or pps >= self.pps
        if not hot:
            if not self.current:
                return
            trace(self.current, sample)
            if not self.current["confirmed"]:
                self.finish()
                return
            if self.quiet_since is None:
                self.quiet_since = t
            if t - self.quiet_since >= 10:
                self.finish()
            return

        self.quiet_since = None
        self.hot += 1
        if not self.current:
            self.current = dict(start=t-dt, peak_mbps=0, peak_pps=0, sources=0,
                                packets=0, dropped=0, oversize=0, megabytes=0, partial=False,
                                bans=0, dry_run=False, series=dict(step=1, points=[]))
        e = self.current
        e.update(end=t, confirmed=self.hot >= 3, peak_mbps=max(e["peak_mbps"], mbps),
                 peak_pps=max(e["peak_pps"], pps),
                 sources=max(e["sources"], sample["active_sources"]))
        trace(e, sample)
        e["packets"] += pps * dt
        e["megabytes"] += mbps * dt / 8
        e["dropped"] += drops[1] * dt if drops else 0
        e["partial"] |= drops is None
        # The part dropped by the size of the packets, which needs no bans. None if the
        # filter did not count it all the time.
        size = sample.get("drop_oversize")
        e["oversize"] = None if size is None or e["oversize"] is None else e["oversize"] + size[1] * dt
        e["bans"] += sample["new_bans"]
        e["dry_run"] |= sample["dry_run"]
        if e["confirmed"] and not 0 <= t - self.drafted < 5:
            self.drafted = t
            self.store(self.draft, e)


class Monitor:
    def __init__(self, iface, detector, geo=None, telegram=None, lost=3):
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,15}", iface):
            raise ValueError("Invalid interface")
        self.iface, self.detector, self.geo = iface, detector, geo
        self.auto_iface = iface == "auto"
        self.geo_updates = SimpleQueue()
        self.history = deque(maxlen=4000)
        self.loads = deque(maxlen=400)
        self.last = None
        self.previous = {}
        self.addresses = {}
        # Country and city of every banned address, None until the first list of them.
        self.origins = None
        # An attack and the places of those banned during it.
        self.struck = None, Counter()
        self.unbans = {}
        self.filter = None
        self.actions = []
        # {port: name} of the servers there are, and of all there have been, for the history.
        self.roster_path = detector.archive.with_name("servers.json")
        try:
            known = [{int(port): str(name) for port, name in names.items()} for names in read(self.roster_path)]
            self.listed, self.names = known
        except (TypeError, ValueError, AttributeError):
            self.listed, self.names = SERVERS, SERVERS
        # What the control service offers for a new server and what became of the last one.
        self.offer = None
        # {port: settings} for the form that changes them and the maps of the project by modes.
        self.current, self.maps = {}, {}
        # The geo-block as the control service sees it.
        self.geoblock = None
        # The version of the project and the backups, from there too.
        self.upkeep = None
        self.build = None
        # Whether it can change permissions and bans, and the whitelist of the filter.
        self.rights = self.whitelist = False
        # Whether the filter is installed and works, None if the control service does not tell.
        self.shield = None
        # What it can do with the host itself, None if it cannot.
        self.host = None
        self.lock = threading.Lock()
        self.status = {}
        self.path = detector.archive.with_name("geography.db")
        self.health_path = detector.archive.with_name("health.db")
        self.health = None
        self.health_retry = 0
        self.minutes_path = detector.archive.with_name("history.db")
        self.minutes = None
        self.minutes_retry = 0
        self.incidents = []
        self.lost = lost
        self.connection = None
        self.schedule = commands.Schedule(detector.archive.with_name("digest.json"))
        self.notice = GameNotice(PLAYERS / "attack.state")
        self.kicks = Kicks(PLAYERS / "kick.state")
        self.messages = Messages(PLAYERS / "message.state")
        # Sent, but not in the journal yet.
        self.said = []
        self.plans = Plans(detector.archive.with_name("plans.json"),
                           self.warn, lambda action, port: send(CONTROL / "control.sock", 'host {"reboot":true}' if port == HOST else f"{action} {port}"))
        self.notify_through(telegram)
        self.retention = int(os.getenv("HISTORY_DAYS", "730"))
        self.available = False
        self.report_lock = threading.Lock()
        self.reports = {}
        self.ratings = {}

    def report(self, period, export=None):
        """The report as JSON or, with the language of `export`, as CSV."""
        if not self.available or period not in ("1", "7", "30", "90", "365", "0"):
            return b"null"
        # Query only when a browser is open. Keep long date ranges off the
        # sampler thread, even if an administrator requests the entire history.
        with self.report_lock:
            now = time.time()
            rules = self.geoblock_rules()
            stamp, known, body = self.reports.get(period, (0, None, None))
            if export or now - stamp >= 30 or known != rules:
                db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
                try:
                    if export:
                        return statistics_csv(db, now, int(period), self.retention, export)
                    data = Geography.report(db, now, int(period), self.retention, rules)
                    data["trends"] = Geography.trends(db, now, int(period), self.retention)
                    data["activity"] = self.activity(data["trends"]["start"] * 86400)
                    body = json.dumps(data).encode()
                    self.reports[period] = now, rules, body
                finally:
                    db.close()
            return body

    def activity(self, since):
        # The players are known without the minutes, which are kept in another file.
        try:
            return history.activity(self.minutes_path, since)
        except sqlite3.Error:
            logging.exception("Cannot read the history")
            return None

    def card(self, account):
        """One player: the history of games with the reasons of leaving, as JSON or None."""
        now = time.time()
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        try:
            data = Geography.card(db, account, now)
        finally:
            db.close()
        if data:
            data["departures"] = departures(self.health_path, data["steam"]) if data["steam"] and self.health else []
        return data and json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()

    def rating(self, steam):
        """Elo of one player from QLStats, asked for by the button on the card."""
        now = time.time()
        # Repeated clicks must not reach the public service.
        known = self.ratings.get(steam)
        if not known or now - known[0] >= 600:
            request = Request(QLSTATS + steam, headers={"User-Agent": "Mozilla/5.0 (qlds monitor)"})
            with urlopen(request, timeout=6) as response:
                data = json.loads(response.read(65536))
            found = next((p for p in data["players"] if p["steamid"] == steam), {})
            # A mode without games has a placeholder of 900.
            modes = [(mode, value["elo"], value["games"]) for mode, value in found.items()
                     if isinstance(value, dict) and value.get("games")]
            known = now, sorted(modes, key=lambda mode: -mode[2])
            fresh_ones = {key: value for key, value in list(self.ratings.items()) if now - value[0] < 600}
            self.ratings = {**fresh_ones, steam: known}
        return json.dumps(dict(time=known[0], modes=known[1])).encode()

    @lru_cache(maxsize=256)
    def lookup(self, ip):
        return locate(self.geo, ip)

    def location(self, ip):
        code, city, _, _ = self.lookup(ip)
        return ", ".join(filter(None, (city, code if code != "??" else "")))

    def control(self, now):
        """{port: state, request in progress, last result} from control/control.py, if it runs."""
        data = read(CONTROL / "servers.json")
        if not fresh(data, now, 10):
            self.actions, self.offer, self.geoblock, self.upkeep, self.rights, self.whitelist, self.shield, self.host = [], None, None, None, False, False, None, None
            return {}
        self.actions = data["log"]
        self.offer = dict(data["new"], created=data["created"], saved=data.get("saved"),
                          loading=data.get("loading"), loaded=data.get("loaded")) if "new" in data else None
        self.current = {int(port): values for port, values in data.get("current", {}).items()}
        self.maps, self.geoblock, self.upkeep = data.get("maps", {}), data.get("geoblock"), data.get("upkeep")
        self.rights, self.whitelist = bool(data.get("people")), bool(data.get("whitelist"))
        self.shield, self.host = data.get("shield"), data.get("host")
        known = {server["port"]: server for server in data.get("servers", ())}
        # The servers go down and come back with the host.
        reboot = self.host and (self.host.get("rebooting") or now - (self.host.get("since") or 0) < STARTUP)
        if "servers" in data:
            self.enlist({port: server["title"] for port, server in known.items()})
        result = {}
        for port in self.listed:
            state, busy = data["states"].get(str(port)), data["busy"].get(str(port))
            if data["states"] and not state:
                # The service is older than the panel and does not know this server.
                continue
            # The others do not touch the running game.
            last = next((entry for entry in reversed(data["log"]) if entry["port"] == port and entry["action"] in ("start", "stop", "restart", "create", "delete")), None)
            stopped = state in ("exited", "created", "missing")
            # A server silent for one of these reasons has not failed.
            expected = bool(stopped or busy or reboot or last and not last["error"] and now - last["end"] < STARTUP)
            result[port] = dict(state=state, busy=busy and busy[0], last=last, stopped=stopped, expected=expected,
                                # Whether it has a secret.cfg, None if the service does not tell.
                                settings=data.get("settings", {}).get(str(port)),
                                deletable=known.get(port, {}).get("deletable", False),
                                editable=port in self.current, changed=port in data.get("changed", ()),
                                # Whether its log can be shown, and the saved ones.
                                log="crashes" in data and state != "missing",
                                crashes=[dict(name=c["name"], time=c["time"]) for c in data.get("crashes", ()) if c["port"] == port],
                                since=last["end"] if last and not last["error"] else 0)
        return result

    def enlist(self, listed):
        """Remember the servers: the panel shows them without the control service too."""
        names = {**self.names, **listed}
        if (listed, names) == (self.listed, self.names):
            return
        self.listed, self.names = listed, names
        temp = self.roster_path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps([listed, names]), encoding="utf-8")
            temp.replace(self.roster_path)
        except OSError:
            logging.exception("Cannot store the list of servers")

    def command(self, text):
        """Ask the control service to start, stop, restart or delete a server, to create or change one with
        the settings from a form or a Workshop item, to set the geo-block, to make a backup or to update the
        project. The service checks them. They hold passwords, never log them."""
        request = re.fullmatch(r"(start|stop|restart|delete) ([0-9]{5})|(?:create|geoblock|upkeep|log|people|whitelist|shield|host|(?:settings|workshop) ([0-9]{5})) (\{.*\})", text)
        if not request or request[4] and not isinstance(json.loads(request[4]), dict):
            raise ValueError("Unknown request")
        with self.lock:
            control = self.control(time.time())
            if text.startswith("geoblock "):
                able = self.geoblock
            elif text.startswith("upkeep "):
                able = self.upkeep
            elif text.startswith(("log ", "people ")):
                able = control
            elif text.startswith("whitelist "):
                able = self.whitelist
            elif text.startswith("host "):
                able = self.host is not None
            elif text.startswith("shield "):
                able = self.shield and self.shield["able"] and self.shield["on"] is False and not self.shield["busy"]
            elif request[3]:
                able = control.get(int(request[3]), {}).get("editable")
            elif request[4]:
                able = self.offer
            else:
                server = control.get(int(request[2]))
                able = server and not server["busy"] and (request[1] != "delete" or server["deletable"])
        if not able:
            return False
        send(CONTROL / "control.sock", text)
        return True

    def geoblock_rules(self):
        """The countries that can enter and whether refused addresses are sampled, None to read geoblock.conf."""
        data = self.geoblock
        if not data:
            return None
        # When it is off, nobody is refused.
        return (None, False) if data["on"] is False else ([code.upper() for code in data["countries"]], data["sample"])

    def geoblock_state(self):
        """The part of it that every page needs. The whole comes for the form only."""
        data = self.geoblock
        return data and dict({key: data[key] for key in ("on", "busy", "answer", "missing")}, count=len(data["countries"]))

    def upkeep_state(self):
        """Also only the part that every page needs."""
        data = self.upkeep
        return data and {key: data[key] for key in ("count", "busy", "answer", "last")}

    def answer_to(self, kind, request):
        """What the control service has written for this request, None until it is there."""
        data = read(CONTROL / f"{kind}.json", 1 << 20)
        return json.dumps(data, ensure_ascii=False).encode() if data and data.get("request") == request else None

    def settings(self, port):
        """What the form of a server starts with, None if the control service has not told it."""
        with self.lock:
            values, known = self.current.get(port), self.maps
        if not values:
            return None
        try:
            played = history.played(self.minutes_path, port, time.time())
        except sqlite3.Error:
            logging.exception("Cannot read the history")
            played = {}
        return json.dumps(dict(values, known=known, played=played), ensure_ascii=False).encode()

    def plan(self, text):
        """Restart or stop a server or reboot the host later, or cancel that."""
        request = re.fullmatch(r"(?:(restart|stop) (1|5|10|match|empty)|cancel) ([0-9]{5})|(?:(reboot) (1|5|10|empty)|cancel) host", text)
        if not request:
            raise ValueError("Unknown request")
        action, when, port = request[1] or request[4], request[2] or request[5], int(request[3] or HOST)
        now = time.time()
        with self.lock:
            if not action:
                return self.plans.cancel(now, port)
            if port == HOST:
                if not self.host_row(())["control"] or when in MINUTES and not self.listeners():
                    return False
                self.plans.add(now, port, action, when)
                return True
            row = next((s for s in self.status.get("servers", ()) if s["port"] == port), None)
            # The players have to hear about it, and only a new plugin tells about the match.
            if (not row or not row["online"] or not row["control"] or not row["control"]["state"] or row["control"]["busy"]
                    or when in MINUTES and "heard" not in row or when == "match" and not row.get("match")):
                return False
            self.plans.add(now, port, action, when)
        return True

    def host_row(self, servers):
        """The host among the servers for the plans: the people of all of them. No `control` while it cannot be rebooted."""
        host = self.host or {}
        able = "rebooting" in host and not host["busy"]
        return dict(port=HOST, online=True, players=[player for server in servers if server["online"] for player in server["players"]],
                    control=dict(stopped=False, busy=None) if able else None)

    def listeners(self):
        """The servers with a plugin that writes to the chat."""
        return [s["port"] for s in self.status.get("servers", ()) if s["online"] and "heard" in s]

    def warn(self, now, text, center, port):
        ports = self.listeners() if port == HOST else [port]
        if ports:
            self.messages.send(now, text, center, ports)

    def message(self, body):
        """Write to the chat of the games."""
        request = json.loads(body)
        if not isinstance(request, dict) or request.keys() != {"text", "center", "ports"}:
            raise ValueError("Not a message")
        text, center, ports = request["text"], request["center"], request["ports"]
        if (not isinstance(text, str) or not text.strip() or len(text) > MESSAGE_LENGTH
                or not text.isprintable() or '"' in text or type(center) is not bool):
            raise ValueError("Wrong text")
        if not isinstance(ports, list) or not ports or any(type(port) is not int for port in ports):
            raise ValueError("Wrong servers")
        with self.lock:
            if not set(self.listeners()).issuperset(ports):
                return False
            self.said.append(self.messages.send(time.time(), text.strip(), center, sorted(set(ports))))
        return True

    def servers(self, now, sources):
        result = []
        control = self.control(now)
        # A game that reports is shown even if nobody has told about it.
        games = {int(path.stem): read(path) for path in PLAYERS.glob("[0-9]*.json") if path.stem.isdecimal()}
        others = {port: self.names.get(port, str(port)) for port, data in games.items()
                  if not control and port not in self.listed and fresh(data, now, 10)}
        for port, name in sorted({**self.listed, **others}.items()):
            row = dict(name=name, port=port, online=False, control=control.get(port))
            result.append(row)
            data = games.get(port)
            # The last snapshot of a stopped or restarted server stays fresh for some seconds.
            if not fresh(data, now, 10) or row["control"] and (
                    row["control"]["stopped"] or data["time"] < row["control"]["since"]):
                self.previous.pop(port, None)
                # Tell a server that is not running from one that went silent.
                if fresh(data, now, math.inf):
                    row.update(seen=data["time"], left=len(data["players"]))
                continue
            prev = self.previous.get(port)
            if prev and data["time"] > prev["time"]:
                dt = data["time"] - prev["time"]
                if "process_cpu" in data and "process_cpu" in prev:
                    cpu = data["process_cpu"] - prev["process_cpu"]
                    if 0 <= cpu and dt <= 10:
                        data["game_cpu"] = round(cpu*100/dt, 1)
                for key in ("rx", "tx"):
                    delta = data[key] - prev[key]
                    if delta >= 0 and dt <= 10:
                        data[key + "_kbps"] = delta * .008 / dt
            if not prev or prev["time"] != data["time"]:
                self.previous[port] = data
            else:
                data = prev
            row.update(data, online=True)
            for player in row["players"]:
                ip = player["ip"]
                player["location"] = self.location(ip)
                player["kbps"] = sources[ip][0] * 1000 if ip in sources else None
        return result

    def bans(self, now, servers, sample):
        """Leave only the bans of players in the sample, with their names. A ban usually follows
        a lost connection, so addresses are remembered for an hour, in memory only."""
        for server in servers:
            for player in server.get("players", ()) if server["online"] else ():
                if player["ip"] and player.get("name"):
                    names = self.addresses.get(player["ip"], (0, {}))[1]
                    names[player["steam"]] = player["name"]
                    self.addresses[player["ip"]] = now, names
        sample = sample or {}
        details = {ban["ip"]: ban for ban in sample.get("banned", ())}
        # The filter describes only the latest bans, a player may be behind them in a large attack.
        active = details.keys() | set(sample.pop("banned_ips", None) or ())
        self.addresses = {ip: seen for ip, seen in self.addresses.items()
                          if now - seen[0] < 3600 or ip in active}
        known = [ip for ip in details if ip in self.addresses]
        known += [ip for ip in self.addresses if ip in active and ip not in details]
        sample["banned"] = [dict(details.get(ip, {}), ip=ip, players=list(self.addresses[ip][1].values())[-5:],
                                 location=self.location(ip)) for ip in known]
        return active

    def ban_origins(self, sample):
        """Count the banned addresses by country and city. Those banned during an attack
        are counted in its record too, which outlives the bans."""
        # An older filter tells only the latest bans.
        ips = sample.get("banned_ips") or [ban["ip"] for ban in sample.get("banned", ())]
        known = self.origins or {}
        places = {ip: known.get(ip) or locate(self.geo, ip)[:2] for ip in ips}
        fresh_ones = Counter(place for ip, place in places.items() if ip not in known)
        event = self.detector.current
        if event and fresh_ones and self.origins is not None:
            if self.struck[0] is not event:
                # After a restart of the panel the event has places already.
                known_places = Counter({(country, city): n for country, city, n in event.get("cities", ())})
                for country, n in event.get("countries", {}).items():
                    known_places[country, ""] += n - sum(m for place, m in known_places.items() if place[0] == country)
                self.struck = event, +known_places
            struck = self.struck[1]
            struck.update(fresh_ones)
            by_country = Counter()
            for (country, _), n in struck.items():
                by_country[country] += n
            event.update(countries=dict(by_country.most_common()), city_count=len(struck),
                         cities=[(*place, n) for place, n in struck.most_common(10)])
        self.origins = places
        countries = Counter(place[0] for place in places.values())
        cities = Counter(places.values())
        return dict(total=len(places), countries=countries.most_common(8), country_count=len(countries),
                    cities=[(*place, n) for place, n in cities.most_common(8)], city_count=len(cities))

    def notify_through(self, bot, error=None):
        """Send the messages with this bot from now on, None turns them off."""
        with self.lock:
            self.telegram, self.telegram_error = bot, error
            self.alerts = Alerts(bot.send, self.lost, bot.show, self.gone) if bot else None

    def gone(self, start, end):
        """How many players lost the connection and how many quit during an attack and right
        after it, as in the report about it. None if the journal does not know."""
        now = time.time()
        if not self.health or now < self.health_retry or start < now - RETENTION:
            return None
        try:
            rows = losses(self.health_path, start, end)
        except sqlite3.Error:
            logging.exception("Cannot read the journal")
            return None
        return sum(lost for _, lost, _ in rows), sum(left for _, _, left in rows)

    def answer(self, command, zone):
        """The answer of the bot to a command."""
        with self.lock:
            incidents, status = self.incidents, self.status
        return commands.answer(command, time.time(), zone, incidents, status, self.gone)

    def daily(self, now):
        """Send the summary of the day when its time comes."""
        bot = self.telegram
        until = self.schedule.due(now, bot)
        if until is None:
            return
        since = commands.day_before(until, bot.zone).timestamp()
        def known(read, path):
            try:
                return read(path, since, until)
            except sqlite3.Error:
                logging.exception("Cannot read the history")
                return None
        bot.send(commands.digest(until, bot.zone, self.incidents, known(history.busiest, self.minutes_path),
                                 known(troubles, self.health_path), self.gone))

    def unban(self, ip):
        """Ask the filter to lift a ban, or "all" of them. It checks the request itself."""
        with self.lock:
            sample = self.status.get("xdp") or {}
        if ip == "all":
            # An older filter does not know this request and says nothing about it.
            if not sample.get("unban") or "cleared" not in sample:
                return False
            self.ask_filter("unban all")
            return True
        with self.lock:
            ban = next((ban for ban in sample.get("banned", ()) if ban["ip"] == ip), None)
            if not sample.get("unban") or not ban:
                return False
        self.ask_filter(f"unban {ip}")
        with self.lock:
            self.unbans[ip] = time.time(), ", ".join(ban["players"])
        return True

    def ask_filter(self, request):
        send(XDP / (self.iface + ".sock"), request)

    def configure(self, body):
        """Ask the filter to pause or to change settings. It checks the values itself."""
        with self.lock:
            sample = self.status.get("xdp") or {}
        if not sample.get("config"):
            return False
        try:
            request = json.loads(body)
        except RecursionError:
            raise ValueError("Too deep") from None
        if not isinstance(request, dict) or not request:
            raise ValueError("Not a set of settings")
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in request.values()):
            raise ValueError("Not a number")
        if request.keys() == {"pause"} and type(request["pause"]) is int:
            self.ask_filter(f"pause {request['pause']}")
        elif request.keys() <= sample["limits"].keys():
            self.ask_filter("set " + json.dumps(request))
        else:
            raise ValueError("Unknown setting")
        return True

    def filter_changes(self, now, sample):
        """Record changed settings and pauses, whoever made them."""
        settings = sample.get("settings")
        if not isinstance(settings, dict):
            return
        current = self.iface, settings, sample.get("paused_until")
        if self.filter and self.filter[0] == self.iface:
            _, before, paused = self.filter
            changes = {key: [before[key], value] for key, value in settings.items()
                       if key in before and before[key] != value}
            if paused != current[2]:
                changes["paused_until"] = [paused, current[2]]
            if changes:
                self.health.filter_changed(now, changes)
        self.filter = current

    def network_sample(self, now):
        paths = XDP.glob("*.json") if self.auto_iface else [XDP / (self.iface + ".json")]
        active = {}
        for path in paths:
            sample = read(path)
            if not isinstance(sample, dict) or sample.get("version") != 1:
                continue
            interval = sample.get("interval")
            if (isinstance(interval, (float, int)) and interval > 0
                    and fresh(sample, now, max(5, interval * 3))
                    and all(key in sample for key in ("sources", "pass", "drop", "elapsed",
                                                       "active_sources", "new_bans", "dry_run"))):
                active[path.stem] = sample
        # Do not silently aggregate or mix measurements from different NICs.
        if len(active) != 1:
            return None
        iface, sample = active.popitem()
        if self.iface != iface:
            self.detector.finish(interrupted=True)
            self.history.clear()
            self.last = None
            self.iface = iface
        return sample

    def collect(self, now):
        while not self.geo_updates.empty():
            old, self.geo = self.geo, self.geo_updates.get()
            self.lookup.cache_clear()
            if self.origins:
                self.origins = {ip: locate(self.geo, ip)[:2] for ip in self.origins}
            if old:
                old.close()
        sample = self.network_sample(now)
        if not sample or (self.last and (sample["time"] < self.last or
                                         sample["time"] - self.last > max(5, sample["interval"] * 3))):
            self.detector.finish(interrupted=True)
            self.last = None
        sources = {}
        tick = None
        if sample:
            sources = sample.pop("sources")
            t = sample["time"]
            if self.last != t:
                self.last = t
                tick = sample
                self.detector.add(sample)
                dropped = sample["drop"] or (None, None)
                self.history.append([t, *sample["pass"], *dropped])
        servers = self.servers(now, sources)
        host = self.host_row(servers)
        self.plans.check(now, [*servers, host])
        if sample:
            sample["origins"] = self.ban_origins(sample)
        # After the origins: they need all the bans, not only those of players.
        active = self.bans(now, servers, sample)
        cpu, ram = None, memory()
        if now >= self.health_retry:
            try:
                if self.health is None:
                    self.health = Health(self.health_path)
                cpu = self.health.update(now, servers)
                if sample:
                    self.filter_changes(now, sample)
                    at, count = sample.get("cleared") or (0, 0)
                    if count and now - at < 60:
                        self.health.unbanned_all(at, count)
                self.health.server_actions(now, self.actions)
                while self.said:
                    self.health.message(self.said[0])
                    self.said.pop(0)
                # Record a removal once the filter confirms it.
                for ip, (asked, names) in list(self.unbans.items()):
                    if sample and sample["time"] > asked and ip not in active:
                        self.health.unbanned(now, names)
                        del self.unbans[ip]
                    elif now - asked > 15:
                        del self.unbans[ip]
            except Exception:
                logging.exception("Health monitoring unavailable")
                self.health_retry = now + 30
        load = None
        # Several observations share one CPU sample, take it once.
        if not self.loads or now - self.loads[-1][0] >= 1 or now < self.loads[-1][0]:
            used, total = ram["ram"] if ram else (0, 0)
            load = (cpu["host"] if cpu else None, cpu["core"] if cpu else None,
                    round(used * 100 / total, 1) if total else None)
            self.loads.append([now, *load])
        if now >= self.minutes_retry:
            try:
                if self.minutes is None:
                    self.minutes = history.History(self.minutes_path)
                self.minutes.add(now, tick, servers, load)
            except Exception:
                logging.exception("Traffic history unavailable")
                self.minutes_retry = now + 30
        d = self.detector
        if self.alerts:
            try:
                self.alerts.check(now, d.current if d.current and d.current["confirmed"] else None, servers)
            except Exception:
                logging.exception("Cannot prepare notifications")
        self.notice.check(now, d)
        self.kicks.check(now, self.actions)
        for server in servers:
            server.pop("disconnects", None)
        # A copy for HTTP threads, the detector keeps changing its own objects.
        current = []
        if d.current and d.current["confirmed"]:
            series = d.current["series"]
            current = [dict(d.current, active=True, series=dict(series, points=list(series["points"])))]
        self.incidents = current + list(d.events)
        return dict(time=now, servers=servers, names=self.names, new=self.offer, geoblock=self.geoblock_state(), upkeep=self.upkeep_state(), rights=self.rights, whitelist=self.whitelist, shield=self.shield, host=self.host and dict(self.host, plan=host.get("plan")), cpu=cpu, memory=ram, geo=bool(self.geo), iface=self.iface,
                    xdp=sample, alert=brief(d.current) if d.current else None,
                    last_attack=brief(d.events[0]) if d.events and 0 <= now - d.events[0]["end"] < 86400 else None,
                    telegram=bool(self.telegram),
                    telegram_error=self.telegram.error if self.telegram else self.telegram_error,
                    limits=[d.mbps, d.pps])

    def run(self):
        geography = None
        retry = 0
        while True:
            now = time.time()
            try:
                with self.lock:
                    self.status = self.collect(now)
                try:
                    self.daily(now)
                except Exception:
                    logging.exception("Cannot send the daily summary")
                if now >= retry:
                    try:
                        if geography is None:
                            geography = Geography(self.path, self.retention)
                        geography.observe(self.status["servers"], self.lookup)
                        if geography.flush(now, self.lookup):
                            self.available = True
                    except Exception:
                        logging.exception("Geography unavailable")
                        self.available = False
                        retry = now + 60
            except Exception:
                logging.exception("Collection failed")
                time.sleep(2)
            time.sleep(.5)

    def chart(self, period, metric):
        now = time.time()
        if (not self.minutes or now < self.minutes_retry
                or not self.health or now < self.health_retry):
            return None
        data = history.report(self.minutes_path, now, period, metric)
        data["marks"] = marks(self.health_path, data["since"], data["until"], self.incidents)
        return json.dumps(data, separators=(",", ":")).encode()

    def attack(self, start):
        """The report about the attack that began at this second, None if there is none."""
        event = next((e for e in self.incidents if int(e["start"]) == start), None)
        if not event:
            return None
        impact, minutes = history.around(self.minutes_path, event["start"], event["end"])
        series = event.get("series")
        if series:
            step = series["step"]
            points = [[round(event["start"] + (slot + .5) * step, 1), *values] for slot, *values in series["points"]]
        else:
            step, points = 60, minutes
        return json.dumps(dict(brief(event), cities=event.get("cities", []), city_count=event.get("city_count", 0),
                               step=step, points=points, coarse=not series, impact=impact,
                               lost=losses(self.health_path, event["start"], event["end"]),
                               left_before=usual_quits(self.health_path, event["start"], event["end"], time.time(),
                                                       self.incidents)),
                          separators=(",", ":"), ensure_ascii=False).encode()

    def response(self, seconds, metric):
        with self.lock:
            if time.time() - self.status.get("time", 0) > 5:
                return None
            # One peak per time bucket, keeping PASS and DROP from the same tick.
            cutoff = self.status["time"] - seconds
            points = {}
            for row in self.history if seconds else ():
                if row[0] < cutoff:
                    continue
                passed, dropped = row[metric], row[metric + 2]
                total = None if dropped is None else passed + dropped
                bucket = int(row[0] / (seconds / 360))
                if bucket not in points or (total or passed) >= (points[bucket][1] or points[bucket][2]):
                    points[bucket] = [row[0], total, passed, dropped]
            load = [row for row in self.loads if row[0] >= cutoff] if seconds == 300 else []
            return json.dumps(dict(self.status, build=self.build, points=list(points.values()), load=load),
                              separators=(",", ":"), ensure_ascii=False).encode()


class Gate:
    """Who may open the panel. `read` returns the password and when it was written, it is asked every
    time: the password may be changed in the panel. A password that is too short changes nothing."""
    def __init__(self, read):
        self.read, self.lock = read, threading.Lock()
        password, _ = read()
        if len(password) < SHORTEST_PASSWORD:
            raise ValueError(f"Use a random password of at least {SHORTEST_PASSWORD} characters")
        self.key = self.header(password)
        # The previous one, and until when it still opens the pages that were open.
        self.old, self.until = b"", 0

    @staticmethod
    def header(password):
        return b"Basic " + base64.b64encode(b"admin:" + password)

    def opens(self, given, strict):
        with self.lock:
            try:
                password, written = self.read()
            except OSError:
                password = b""
            if len(password) >= SHORTEST_PASSWORD and self.header(password) != self.key:
                self.old, self.until, self.key = self.key, written + OLD_PASSWORD, self.header(password)
            if hmac.compare_digest(given, self.key):
                return True
            return not strict and time.time() < self.until and hmac.compare_digest(given, self.old)


def application(monitor, password):
    """`password` is the password itself or a function for Gate."""
    gate = Gate(password if callable(password) else lambda: (password, 0))
    files = {path: ((ROOT / name).read_bytes(), mime) for path, name, mime in [
        ("/", "index.html", "text/html"), ("/style.css", "style.css", "text/css"),
        ("/favicon.svg", "favicon.svg", "image/svg+xml"),
        ("/english.js", "english.js", "text/javascript"),
        ("/i18n.js", "i18n.js", "text/javascript"),
        ("/chart.js", "chart.js", "text/javascript"),
        ("/dashboard.js", "dashboard.js", "text/javascript"),
        ("/geography.js", "geography.js", "text/javascript"),
        ("/player.js", "player.js", "text/javascript"),
        ("/filter.js", "filter.js", "text/javascript"),
        ("/statistics.js", "statistics.js", "text/javascript"),
        ("/attack.js", "attack.js", "text/javascript"),
        ("/telegram.js", "telegram.js", "text/javascript"),
        ("/create.js", "create.js", "text/javascript"),
        ("/plan.js", "plan.js", "text/javascript"),
        ("/edit.js", "edit.js", "text/javascript"),
        ("/rules.js", "rules.js", "text/javascript"),
        ("/geoblock.js", "geoblock.js", "text/javascript"),
        ("/upkeep.js", "upkeep.js", "text/javascript"),
        ("/log.js", "log.js", "text/javascript"),
        ("/people.js", "people.js", "text/javascript"),
        ("/whitelist.js", "whitelist.js", "text/javascript"),
        ("/host.js", "host.js", "text/javascript"),
        ("/say.js", "say.js", "text/javascript"),
        ("/world.json", "world.json", "application/json")]}
    # An open page loads itself again after an update.
    monitor.build = hashlib.sha256(b"".join(body for body, _ in files.values())).hexdigest()[:12]
    headers = [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
               ("Referrer-Policy", "no-referrer"),
               ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")]

    def serve(env, start):
        # The page turns to /login with the new password, see host.js.
        if not gate.opens(env.get("HTTP_AUTHORIZATION", "").encode(), env["PATH_INFO"] == "/login"):
            start("401 Unauthorized", headers + [("WWW-Authenticate", 'Basic realm="QL monitor"')])
            return [b""]
        path = env["PATH_INFO"]
        if path == "/login":
            start("200 OK", headers)
            return [b""]
        if path == "/api":
            query = env["QUERY_STRING"].split("&")
            seconds = {"5m": 300, "30m": 1800, "1h": 3600}.get(query[0], 0)
            body = monitor.response(seconds, 2 if "pps" in query else 1)
            if not body:
                start("503 Service Unavailable", headers)
                return [b""]
            mime = "application/json"
        elif path == "/telegram" and env["REQUEST_METHOD"] == "GET":
            body = json.dumps(monitor.connection.state()).encode()
            mime = "application/json"
        elif path in ("/unban", "/filter", "/server", "/plan", "/telegram", "/message"):
            # Another site can make the browser send the saved password, but not this
            # header: that needs a permission this server never gives.
            if (env["REQUEST_METHOD"] != "POST" or env.get("HTTP_X_PANEL") != path[1:]
                    or env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin"):
                start("403 Forbidden", headers)
                return [b""]
            length = env.get("CONTENT_LENGTH") or "0"
            # The settings may come with a long list of maps.
            limit = {"/server": 8000, "/message": 4096}.get(path, 512)
            text = env["wsgi.input"].read(min(int(length), limit)).decode("utf-8", "replace") if length.isdecimal() else ""
            try:
                done = {"/unban": monitor.unban, "/filter": monitor.configure, "/server": monitor.command, "/plan": monitor.plan, "/message": monitor.message,
                        "/telegram": lambda text: monitor.connection.ask(text)}[path](text)
                status = "204 No Content" if done else "404 Not Found"
            except ValueError:
                status = "400 Bad Request"
            except OSError:
                logging.exception("Cannot pass the request on")
                status = "502 Bad Gateway"
            start(status, headers)
            return [b""]
        elif path in ("/geoblock", "/upkeep"):
            state = monitor.geoblock if path == "/geoblock" else monitor.upkeep
            if not state:
                start("404 Not Found", headers)
                return [b""]
            body = json.dumps(state).encode()
            mime = "application/json"
        elif path == "/backup":
            name = env["QUERY_STRING"]
            if env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin" or not BACKUP.fullmatch(name):
                start("400 Bad Request", headers)
                return [b""]
            try:
                file = open(BACKUPS / name, "rb")
            except OSError:
                start("404 Not Found", headers)
                return [b""]
            start("200 OK", headers + [("Content-Type", "application/gzip"), ("Content-Length", str(os.fstat(file.fileno()).st_size)),
                                      ("Content-Disposition", f'attachment; filename="{name}"')])
            return env.get("wsgi.file_wrapper", FileWrapper)(file, 65536)
        elif path in ("/log", "/people", "/whitelist", "/host"):
            # The page asks again until the service has written it.
            body = monitor.answer_to(path[1:], env["QUERY_STRING"]) or b"null"
            mime = "application/json"
        elif path == "/settings":
            if not re.fullmatch(r"[0-9]{5}", env["QUERY_STRING"]):
                start("400 Bad Request", headers)
                return [b""]
            body = monitor.settings(int(env["QUERY_STRING"]))
            if not body:
                start("404 Not Found", headers)
                return [b""]
            mime = "application/json"
        elif path == "/history":
            query = re.fullmatch(r"(5m|30m|1h|24h|7d|30d|[0-9]{10}-[0-9]{10})&(mbps|pps)", env["QUERY_STRING"])
            try:
                body = monitor.chart(*query.groups()) if query else b""
            except ValueError:
                body = b""
            if body == b"":
                start("400 Bad Request", headers)
                return [b""]
            if not body:
                start("503 Service Unavailable", headers)
                return [b""]
            mime = "application/json"
        elif path == "/events":
            query = re.fullmatch(r"(1|24|168|720)&(all|problems|attack|disconnect|cpu|gap|unban|filter|server)&([0-9]{1,3})",
                                 env["QUERY_STRING"])
            if not query:
                start("400 Bad Request", headers)
                return [b""]
            now = time.time()
            if not monitor.health or now < monitor.health_retry or now - monitor.status.get("time", 0) > 5:
                start("503 Service Unavailable", headers)
                return [b""]
            hours, kind, page = query.groups()
            body = json.dumps(timeline(monitor.health_path, now, int(hours), kind, int(page),
                                       monitor.incidents)).encode()
            mime = "application/json"
        elif path == "/attack":
            if not re.fullmatch(r"[0-9]{1,12}", env["QUERY_STRING"]):
                start("400 Bad Request", headers)
                return [b""]
            try:
                body = monitor.attack(int(env["QUERY_STRING"]))
            except sqlite3.Error:
                logging.exception("Cannot read the history")
                start("503 Service Unavailable", headers)
                return [b""]
            if not body:
                start("404 Not Found", headers)
                return [b""]
            mime = "application/json"
        elif path == "/statistics.csv":
            period, _, language = env["QUERY_STRING"].partition("&")
            body = monitor.report(period, export="en" if language == "en" else "ru")
            if body == b"null":
                start("503 Service Unavailable", headers)
                return [b""]
            days = min(int(period) or monitor.retention, monitor.retention)
            filename = f"ql-statistics-{time.strftime('%Y-%m-%d', time.gmtime())}-{days}d.csv"
            start("200 OK", headers + [("Content-Type", "text/csv; charset=utf-8"),
                                      ("Content-Disposition", f'attachment; filename="{filename}"')])
            return [body]
        elif path == "/player":
            account = re.fullmatch(r"[0-9]{17}|[0-9A-F]{12}", env["QUERY_STRING"])
            if not account or not monitor.available:
                start("503 Service Unavailable" if account else "400 Bad Request", headers)
                return [b""]
            body = monitor.card(account[0])
            if not body:
                start("404 Not Found", headers)
                return [b""]
            mime = "application/json"
        elif path == "/rating":
            # Only the panel itself may make this server ask QLStats.
            if env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin":
                start("403 Forbidden", headers)
                return [b""]
            if not re.fullmatch(r"[0-9]{17}", env["QUERY_STRING"]):
                start("400 Bad Request", headers)
                return [b""]
            try:
                body = monitor.rating(env["QUERY_STRING"])
            except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
                logging.warning("QLStats unavailable: %s", type(error).__name__)
                start("502 Bad Gateway", headers)
                return [b""]
            mime = "application/json"
        elif path == "/geography":
            body = monitor.report(env["QUERY_STRING"])
            mime = "application/json"
        elif path in files:
            body, mime = files[path]
        else:
            start("404 Not Found", headers)
            return [b""]
        start("200 OK", headers + [("Content-Type", mime + "; charset=utf-8")])
        return [body]
    return serve


if __name__ == "__main__":
    from waitress import serve

    logging.basicConfig(level=logging.INFO)
    auto = os.getenv("GEOIP_AUTO", "1") == "1"
    geo, current = cached_city(ARCHIVE.parent, CONFIG, auto)
    detector = Detector(float(os.getenv("ALERT_MBPS", "10")),
                        float(os.getenv("ALERT_PPS", "20000")), ARCHIVE)
    monitor = Monitor(os.getenv("XDP_IFACE", "auto"), detector, geo, lost=int(os.getenv("ALERT_LOST", "3")))
    monitor.connection = Connection(CONFIG / "telegram.json", ARCHIVE.with_name("telegram.json"), monitor.notify_through,
                                    partial(commands.listen, answer=monitor.answer))
    app = application(monitor, partial(password, ARCHIVE.parent, CONFIG))
    if auto:
        threading.Thread(target=maintain_city, args=(ARCHIVE.parent, current, monitor.geo_updates, download_rate),
                         daemon=True).start()
    threading.Thread(target=monitor.run, daemon=True).start()
    serve(app, host="0.0.0.0", port=8787, threads=2, connection_limit=32,
          max_request_body_size=8192, max_request_header_size=8192)
