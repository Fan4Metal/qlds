#!/usr/bin/env python3
"""Lets the monitoring panel start, stop and restart the game servers.

The panel runs in a container without access to Docker, which would amount to root
on the host. This service runs on the host instead. It takes requests such as
"restart 27960" from a local socket, for the game servers of this project only, and
publishes their state next to the socket. "create {...}" makes a new server of any mode
in instances/, from the form of the panel and, if asked, the settings of another server.
"delete 27966" moves such a server to instances/deleted/. "settings 27960 {...}" changes the
settings and the maps of any server, they work after a restart. The panel gets the names in
the settings, but never the passwords. "workshop 27960 {...}" downloads an item of the Steam
Workshop with maps for a server, with the bans of the XDP filter paused meanwhile.
"geoblock {...}" turns the geo-block of the game ports on or off and sets the open countries
and the exceptions, see geoblock.py. "upkeep {...}" makes a backup or puts a new version of the
project in place, see backup.py and update.py. "log {...}" writes the end of the log of a server
or a saved one next to the socket, without passwords and addresses. "people {...}" does the same
with the permissions and bans of the players and changes them, see people.py, and
"whitelist {...}" with the whitelist of the XDP filter, see whitelist.py. "shield {...}"
installs that filter, see shield.py. "host {...}" changes the password of the panel or
reboots the host, see host.py.

When a server crashes, the end of its log is saved to crashes/ in the project: the log
that Docker keeps is lost as soon as the container is created again.

    sudo python3 control/control.py install     # start now and at every boot
    sudo python3 control/control.py status
    sudo python3 control/control.py uninstall   # the panel loses the buttons
    sudo python3 control/control.py paused COMMAND ...   # with the bans of the filter paused

No dependencies besides Python 3.8+ and Docker Compose.
"""
from collections import deque
from contextlib import contextmanager, nullcontext
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
import logging
import os
from pathlib import Path
from queue import SimpleQueue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import NamedTuple, Optional
from urllib.parse import quote, urlencode
from urllib.request import urlopen
import zipfile

import backup
from geoblock import Geoblock, outside
import host
import logs
import people
import rules
from shield import Shield
from update import Upkeep
import whitelist

# Game port: service in compose.yml, written by hand.
STANDARD = {27960: "ffa", 27961: "instagib_ffa_pql", 27962: "duel", 27963: "tdm", 27964: "ctf", 27965: "ca"}
# A folder of servers/ with the settings of a mode: what the names of the servers call it.
MODES = {"ffa": "FFA", "instagib_ffa_pql": "Instagib", "duel": "Duel", "tdm": "TDM", "ctf": "CTF", "ca": "CA"}
# Ports of the servers made in the panel. geoblock.conf and the filter cover the same range.
PORTS = range(27960, 27976)
# Their Redis databases. The first six belong to compose.yml, Redis has 16.
DATABASES = range(6, 16)
ACTIONS = ("start", "stop", "restart", "delete")
PROJECT = Path(__file__).resolve().parents[1]
# A folder with the settings of every server, inside the project.
FOLDER = "servers"
# The servers made in the panel, each in a folder of its own: instance.json, secret.cfg and,
# instead of the maps of its mode, mappool.txt. Not in Git.
INSTANCES = "instances"
DELETED = "deleted"
COMPOSE = "compose.json"
RUN = Path("/run/qlds-control")
UNIT = "qlds-control.service"
UNIT_FILE = Path("/etc/systemd/system") / UNIT
INTERVAL = 2
# A request with a form.
REQUEST_SIZE = 8192
# What the form sets, by the names in the request.
TEXTS = {"name": "sv_hostname", "top": "qlx_serverBrandTopField", "bottom": "qlx_serverBrandBottomField", "tags": "sv_tags"}
PASSWORDS = {"rcon": "zmq_rcon_password", "stats": "zmq_stats_password", "private": "sv_privatePassword"}
TEXT_LENGTH = 64
# What the panel calls the server.
TITLE_LENGTH = 24
# Stands for the mode in a name taken from another server.
MODE = "{mode}"
# The first ends a value in a config, the game refuses all three in the public settings.
FORBIDDEN = set('"\\;')
# The players in the game at once, the others watch. In a team mode those of one team.
PLAYING = "teamsize"
START = "serverstartup"
# The map that changemap.py loads when the last player leaves.
IDLE_MAP = "qlx_defaultMapToChangeTo"
RANDOM = "startRandomMap"
# The first map of a container: a label shows it in the list of containers.
START_LABEL = "qlds.start"
# The same for the list of plugins.
PLUGINS_LABEL = "qlds.plugins"
MAP = re.compile("[a-z0-9_-]{1,40}")
MAPS = 300
# The first line of a list of maps in instances/ that repeats the one of the mode. The file
# itself stays: the container has it mounted and would not start without it.
FOLLOWS = "# As in the mode. The control service keeps this file up to date.\n"
GAME = "/home/steam/ql/baseq3"
STEAMAPPS = "/home/steam/ql/steamapps"
# The user in the containers of the games.
GAMER = 1000
STEAM = "https://api.steampowered.com/ISteamRemoteStorage/"
QUAKE_LIVE = 282440
ITEM = re.compile("[1-9][0-9]{5,11}")
ITEM_SIZE = 1 << 30
# What stays free on the disk after a download.
DISK = 2 << 30
# The filter would ban the source of a download. It takes at most an hour of a pause.
FILTER = Path("/run/xdp-rate-monitor")
PAUSE = 1800
# The previous settings, next to the present ones.
PREVIOUS = ".previous"
# The first start of a server may download the image and the maps.
COMPOSE_TIMEOUT = 3600
# The logs of crashes, inside the project.
CRASHES = "crashes"
# Memory in MB that has to be available before one more server starts. An empty one takes
# about 90, with players 120. A host with less than that left stopped answering. The same
# before steamcmd downloads something, it takes about 170.
MEMORY = 250
CRASH_LINES = 5000
CRASH_FILES = 50
CRASH_NAME = re.compile(r"([0-9]{8}T[0-9]{6}Z)-([a-z_]+(?:-[0-9]{5})?)\.log")
# As many lines of the present log go to the panel. If logins fill the log, up to so many are
# searched for them.
LOG_LINES = 500
LOG_SEARCH = 60000
# A server that cannot start crashes over and over, Docker waits up to a minute between
# the attempts. Only the first crash of such a row is saved.
CRASH_ROW = 120
RETRY = 5


class DockerError(Exception):
    pass


class Server(NamedTuple):
    service: str
    mode: str
    title: str
    # Relative to the project.
    folder: str
    # The Redis database, None for a server of compose.yml.
    database: Optional[int] = None


# Files of the instances change in two threads.
FILES = threading.RLock()


def instance(path):
    """The server in this folder of instances/ and its port, None if there is none."""
    try:
        data = json.loads((path / "instance.json").read_text(encoding="utf-8"))
        port, mode, title, database = (data[key] for key in ("port", "mode", "title", "database"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if type(port) is not int or port not in PORTS or mode not in list(MODES) or not isinstance(title, str) or type(database) is not int:
        return None
    return port, Server(f"{mode}-{port}", mode, title, f"{INSTANCES}/{path.name}", database)


def instances():
    """{port: server} of those made in the panel."""
    found = map(instance, sorted((PROJECT / INSTANCES).glob("*-*")))
    return {port: server for port, server in filter(None, found) if server.folder == f"{INSTANCES}/{server.service}"}


def servers():
    """{port: server}. One from compose.yml that was never set up gives its port away."""
    return {**{port: Server(name, name, MODES[name], f"{FOLDER}/{name}") for port, name in STANDARD.items()}, **instances()}


class DockerConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def docker(method, path, body=None, timeout=60, raw=False):
    """One request to the Docker API, much cheaper than starting the docker command."""
    connection = DockerConnection("docker", timeout=timeout)
    try:
        connection.request(method, path, body and json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        text = response.read()
        # 304: the container is in the requested state already.
        if response.status >= 400:
            try:
                text = json.loads(text)["message"]
            except (ValueError, KeyError, TypeError):
                text = f"HTTP {response.status}"
            raise DockerError(text)
        if raw:
            return text
        return json.loads(text) if text else None
    except (OSError, HTTPException, ValueError) as error:
        raise DockerError(f"Docker is unavailable: {error}") from None
    finally:
        connection.close()


def containers():
    """{port: container} of the game servers that have been created."""
    labels = [f"com.docker.compose.project.working_dir={PROJECT}", "com.docker.compose.oneoff=False"]
    found = docker("GET", "/containers/json?all=1&filters=" + quote(json.dumps({"label": labels})), timeout=10)
    services = {c["Labels"].get("com.docker.compose.service"): c for c in found}
    return {port: services[server.service] for port, server in servers().items() if server.service in services}


def present(found):
    """The servers to show: those that have settings or a container."""
    return {port: server for port, server in sorted(servers().items()) if port in found or settings(server).is_file()}


def settings(server):
    return PROJECT / server.folder / "secret.cfg"


def line(cvar):
    return re.compile(rf'^([ \t]*seta?[ \t]+{cvar}[ \t]+)("[^"\r\n]*"|[^\s"]+)', re.M | re.I)


def get(text, cvar):
    """The value a config leaves in effect, None if it does not set one."""
    found = line(cvar).findall(text)
    return found[-1][1].strip('"') if found else None


def put(text, cvar, value):
    text, count = line(cvar).subn(lambda match: f'{match[1]}"{value}"', text)
    if not count:
        text += ("" if text.endswith("\n") or not text else "\n") + f'set {cvar} "{value}"\n'
    return text


def cut(text, cvar):
    """The config without a value of its own for this one."""
    return re.sub(line(cvar).pattern + r"[^\r\n]*(\r?\n|\Z)", "", text, flags=re.M | re.I)


def unnamed(name, mode):
    """The name of a server for another one, with a mark in place of the mode."""
    value, count = re.subn(rf"\b{MODES[mode]}\b", MODE, name, flags=re.I)
    return value if count else f"{name} {MODE}".strip()


def read_settings(path):
    try:
        return path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def slots(mode):
    """The number of slots the project gives a server."""
    value = get(read_settings(PROJECT / FOLDER / mode / "autoexec.cfg") or "", "sv_maxClients")
    return int(value) if value and value.isdecimal() else 16


def admin():
    """The first admin of access.txt, for the first server: later ones take the owner of another."""
    text = read_settings(PROJECT / "access.txt") or ""
    return next(iter(re.findall(r"^[ \t]*(7656119[0-9]{10})[ \t]*\|[ \t]*admin\b", text, re.M)), "")


def offer(listed):
    """What the panel offers for a new server. No passwords."""
    def draft(text, mode):
        values = shown_texts(text)
        for key in ("name", "top"):
            values[key] = values[key] and unnamed(values[key], mode)
        values["tags"] = ",".join(t for t in values["tags"].split(",") if t.strip().lower() != MODES[mode].lower())
        return {**{key: value[:TEXT_LENGTH] for key, value in values.items()}, "owner": get(text, "qlx_owner") or ""}

    sources = {port: draft(text, server.mode) for port, server in listed.items()
               for text in [read_settings(settings(server))] if text}
    return dict(modes=[dict(id=mode, title=title, slots=slots(mode)) for mode, title in MODES.items()],
                sources=sources, owner=admin())


def check_title(title):
    if (not isinstance(title, str) or not title.strip() or len(title) > TITLE_LENGTH or not title.isprintable()
            or FORBIDDEN & set(title)):
        raise DockerError(f"The name in the panel: 1 to {TITLE_LENGTH} characters without quotes, semicolons and backslashes")


def check_password(form, key, cvar, shortest, longest):
    value = form.get(key)
    if not isinstance(value, str) or not re.fullmatch(rf"[!-~]{{{shortest},{longest}}}", value) or FORBIDDEN & set(value):
        raise DockerError(f"{cvar}: {shortest} to {longest} Latin letters, digits and signs "
                          "without spaces, quotes, semicolons and backslashes")


def check_values(form):
    """What both forms have."""
    for key, cvar in TEXTS.items():
        value = form.get(key)
        if not isinstance(value, str) or len(value) > TEXT_LENGTH or not value.isprintable() or FORBIDDEN & set(value):
            raise DockerError(f"{cvar}: up to {TEXT_LENGTH} characters without quotes, semicolons and backslashes")
    if not form["name"].strip():
        raise DockerError("sv_hostname is empty")
    if not isinstance(form.get("owner"), str) or not re.fullmatch("7656119[0-9]{10}", form["owner"]):
        raise DockerError("qlx_owner must be a SteamID64")
    if type(form.get("slots")) is not int or not 2 <= form["slots"] <= 64:
        raise DockerError("sv_maxClients must be from 2 to 64")


def check_form(form):
    """The panel is trusted less than this service, so everything is checked here."""
    if not form.keys() <= {"mode", "title", "source", "owner", "slots", "join", *TEXTS, *PASSWORDS}:
        raise DockerError("Unknown settings in the request")
    if form.get("mode") not in list(MODES):
        raise DockerError("Unknown mode")
    check_title(form.get("title"))
    check_values(form)
    if form.get("join") != "":
        check_password(form, "join", "g_password", 1, 32)
    if form.keys() & PASSWORDS.keys():
        for key, cvar in PASSWORDS.items():
            check_password(form, key, cvar, 8, 64)
    elif form.get("source") is None:
        raise DockerError("Passwords are missing")
    if form.get("source") is not None and (type(form["source"]) is not int or form["source"] not in servers()):
        raise DockerError("Unknown server to take the settings from")


def pool(text):
    """{map: factory} of a list of maps, in its order."""
    lines = (row.strip().lower().partition("|") for row in text.splitlines() if not row.lstrip().startswith("#"))
    return {name.strip(): factory.strip() for name, _, factory in lines if MAP.fullmatch(name.strip())}


def pool_of_mode(mode):
    folder = PROJECT / FOLDER / mode
    return next(iter(sorted(folder.glob("mappool*.txt"))), folder / "mappool.txt")


def own_pool(server):
    return PROJECT / INSTANCES / server.service / "mappool.txt"


def pool_file(server):
    """The list of maps in effect: its own one or that of the mode."""
    return own_pool(server) if own_pool(server).is_file() else pool_of_mode(server.mode)


def workshop_ids(path):
    rows = (row.split() for row in (read_settings(path) or "").splitlines())
    return [row[0] for row in rows if row and ITEM.fullmatch(row[0])]


def own_workshop(server):
    """The Workshop items of the project and of the server itself, as the game reads them."""
    return PROJECT / INSTANCES / server.service / "workshop.txt"


def workshop_file(server):
    return own_workshop(server) if own_workshop(server).is_file() else PROJECT / "workshop.txt"


def own_items(server):
    """[{id, title, maps}] that the panel has added to a server."""
    try:
        items = json.loads(own_workshop(server).with_suffix(".json").read_text(encoding="utf-8"))
        return [dict(id=item["id"], title=item["title"], maps=item["maps"]) for item in items if ITEM.fullmatch(item["id"])]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def item_folder(folder, item):
    return Path(folder) / "workshop/content" / str(QUAKE_LIVE) / item


# {folder of an item: (its time, maps)}
SCANNED = {}


def item_maps(folder, item):
    """The names of the maps in a downloaded Workshop item."""
    path = item_folder(folder, item)
    stamp = saved_at(path)
    if SCANNED.get(path, (None,))[0] != stamp:
        names = set()
        for file in path.glob("*.pk3"):
            try:
                with zipfile.ZipFile(file) as archive:
                    names.update(re.findall(r"^maps/([^/\n]+)\.bsp$", "\n".join(archive.namelist()).lower(), re.M))
            except (OSError, zipfile.BadZipFile):
                logging.warning("Cannot read %s", file)
        SCANNED[path] = stamp, sorted(filter(MAP.fullmatch, names))
    return SCANNED[path][1]


def steamapps(found):
    """The folder on the host with the downloaded items, None while there is no game server."""
    mounts = (mount for container in found.values() for mount in container.get("Mounts") or ())
    return next((mount["Source"] for mount in mounts if mount.get("Destination") == STEAMAPPS), None)


def known_maps(folder=None):
    """{mode: {map: whether it is on}} of the project, some are switched off in the lists."""
    result = {}
    for mode in MODES:
        text = read_settings(pool_of_mode(mode)) or ""
        rows, on = re.findall(r"^[ \t]*#?[ \t]*([A-Za-z0-9_-]+)\|", text, re.M), pool(text)
        result[mode] = {name: name in on for name in sorted(map(str.lower, rows)) if MAP.fullmatch(name)}
    if folder:
        # Items of the project may hold more maps than the lists name.
        result["workshop"] = {name: False for item in workshop_ids(PROJECT / "workshop.txt") for name in item_maps(folder, item)}
    return result


def shown_texts(text):
    """The names in a config as the panel gets them."""
    return {key: "".join(c for c in get(text, cvar) or "" if c.isprintable() and c not in FORBIDDEN)[:TEXT_LENGTH]
            for key, cvar in TEXTS.items()}


def number(texts, cvar, default):
    """The value of the first config that sets this one."""
    for text in texts:
        value = get(text or "", cvar)
        if value and value.isdecimal():
            return int(value)
    return default


def startup(texts):
    """The first map and its factory, no map if it is a random one."""
    value = next(filter(None, (get(text or "", START) for text in texts)), "").split()
    return (value[1].lower(), value[2]) if len(value) == 3 and value[0].lower() == "map" else ("", None)


def first_map(server):
    """What a server has to start with, None for a random map. The image passes this cvar on
    the command line, which is stronger than any config, so it goes there by SERVERSTARTUP."""
    name, factory = startup([read_settings(settings(server))])
    return f"map {name} {factory}" if MAP.fullmatch(name) and MAP.fullmatch(factory.lower()) else None


def plugin_list(server):
    """The plugins a server has to load, None for all of them. Passed on the command line too,
    so the list in a config works only through QLX_PLUGINS."""
    texts = read_settings(settings(server)), read_settings(PROJECT / FOLDER / server.mode / "autoexec.cfg")
    chosen = next(filter(None, (rules.listed(text, get) for text in texts)), None)
    return chosen and ",".join(chosen)


def current(server):
    """The settings of a server for the form that changes them, None without a config. No passwords."""
    text = read_settings(settings(server))
    if text is None:
        return None
    texts = text, read_settings(PROJECT / FOLDER / server.mode / "autoexec.cfg")
    maps = read_settings(pool_file(server)) or ""
    own = own_pool(server).is_file() and not maps.startswith(FOLLOWS)
    return dict(shown_texts(text), title=server.title, mode=server.mode, owner=get(text, "qlx_owner") or "",
                slots=number(texts, "sv_maxClients", 16), playing=number(texts, PLAYING, 0),
                locked=bool(get(text, "g_password")), start=startup([text])[0], maps=list(pool(maps)), own_maps=own,
                items=own_items(server), **rules.current(server.mode, text, texts[1], PROJECT / "minqlx-plugins", get))


def write_file(path, data, like):
    """Put a file in place at once, with the owner and the mode of another one."""
    owner, temp = like.stat(), path.with_name(path.name + ".tmp")
    temp.unlink(missing_ok=True)
    # Closed to others until it gets the mode of the original.
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with open(descriptor, "wb") as file:
        file.write(data)
    os.chown(temp, owner.st_uid, owner.st_gid)
    os.chmod(temp, owner.st_mode & 0o777)
    os.replace(temp, path)


def own_folder(server):
    """The folder in instances/ for the files that differ from those of the mode."""
    folder, owner = PROJECT / INSTANCES / server.service, (PROJECT / INSTANCES).stat()
    if not folder.is_dir():
        folder.mkdir(mode=0o755)
        os.chown(folder, owner.st_uid, owner.st_gid)
    return folder


def follow_project():
    """Bring what the files in instances/ take from the project up to date."""
    common = read_settings(PROJECT / "workshop.txt") or ""
    listed = workshop_ids(PROJECT / "workshop.txt")
    everything = {item["id"]: None for server in servers().values() for item in own_items(server)}
    files = {own_workshop(server): own_items(server) for server in servers().values() if own_workshop(server).is_file()}
    if everything or (PROJECT / INSTANCES / "workshop.txt").is_file():
        # For the service that downloads the items.
        files[PROJECT / INSTANCES / "workshop.txt"] = [dict(id=item) for item in everything]
    for path, items in files.items():
        text = common.rstrip("\n") + "\n# Added in the panel\n" + "".join(item["id"] + "\n" for item in items if item["id"] not in listed)
        if read_settings(path) != text:
            write_file(path, text.encode("utf-8", "surrogateescape"), PROJECT / "workshop.txt")
    for server in servers().values():
        path = own_pool(server)
        text = read_settings(path)
        if text is not None and text.startswith(FOLLOWS):
            data = FOLLOWS.encode() + pool_of_mode(server.mode).read_bytes()
            if data != path.read_bytes():
                write_file(path, data, pool_of_mode(server.mode))


def change_settings(port, form):
    """Write the changes of a form to the files of a server. They work after a restart."""
    server = servers()[port]
    before = current(server)
    if before is None:
        raise DockerError(f"{server.folder}/secret.cfg is missing")
    if not form.keys() <= {"title", "owner", "slots", "playing", "join", "maps", "start", "rules", "plugins", *TEXTS, *PASSWORDS}:
        raise DockerError("Unknown settings in the request")
    check_values(form)
    if type(form.get("playing")) is not int or not 0 <= form["playing"] <= 64:
        raise DockerError(f"{PLAYING} must be from 0 to 64")
    if form.get("join"):
        check_password(form, "join", "g_password", 1, 32)
    elif form.get("join", "") != "":
        raise DockerError("g_password is not a text")
    for key in form.keys() & PASSWORDS.keys():
        check_password(form, key, PASSWORDS[key], 8, 64)
    rules.check(form, before)
    title = form.get("title", server.title)
    if title != server.title:
        check_title(title)
        title = title.strip()
        if server.database is None:
            raise DockerError("The name of a server of compose.yml does not change")
        if title.lower() in (other.title.lower() for place, other in servers().items() if place != port):
            raise DockerError(f"There is a server called {title} already")
    known = {*before["maps"], before["start"]}.union(*known_maps(steamapps(containers())).values(), *(item["maps"] for item in before["items"]))
    maps, start = form.get("maps", before["maps"]), form.get("start", before["start"])
    if maps is not None and (not isinstance(maps, list) or not 0 < len(maps) <= MAPS or any(not isinstance(name, str) for name in maps)):
        raise DockerError(f"The list of maps: 1 to {MAPS} names")
    unknown = {*(maps or ()), start or before["start"]} - known if isinstance(start, str) else {"?"}
    if unknown:
        raise DockerError(f"Unknown map: {str(min(unknown))[:40]}")

    path = settings(server)
    old = text = read_settings(path)
    # Only what has changed: the panel does not show everything a config may hold.
    for key, cvar in TEXTS.items():
        if form[key].strip() != before[key].strip():
            text = put(text, cvar, form[key].strip())
    for key, cvar in (("owner", "qlx_owner"), ("slots", "sv_maxClients"), ("playing", PLAYING)):
        if form[key] != before[key]:
            text = put(text, cvar, form[key])
    if "join" in form and (form["join"] or before["locked"]):
        text = put(text, "g_password", form["join"])
    for key in form.keys() & PASSWORDS.keys():
        text = put(text, PASSWORDS[key], form[key])
    text = rules.change(text, form, before, put, cut)
    common = read_settings(PROJECT / FOLDER / server.mode / "autoexec.cfg") or ""
    factory = startup([common])[1] or server.mode
    if start != before["start"]:
        text = put(text, START, f"map {start} {factory}" if start else RANDOM)
        idle = start or get(common, IDLE_MAP)
        if idle:
            text = put(text, IDLE_MAP, idle)
    with FILES:
        if text != old:
            write_file(path.with_name(path.name + PREVIOUS), old.encode("utf-8", "surrogateescape"), path)
            write_file(path, text.encode("utf-8", "surrogateescape"), path)
        if "maps" in form and (maps is None and before["own_maps"] or maps is not None and set(maps) != set(before["maps"])):
            mode = pool_of_mode(server.mode)
            # A map may have been listed with a factory of its own.
            factories = pool(read_settings(pool_file(server)) or "")
            data = (FOLLOWS.encode() + mode.read_bytes() if maps is None else
                    "".join(f"{name}|{factories.get(name) or factory}\n" for name in sorted(set(maps))).encode())
            write_file(own_folder(server) / "mappool.txt", data, mode)
        if title != server.title:
            file = PROJECT / server.folder / "instance.json"
            data = json.loads(file.read_text(encoding="utf-8"))
            write_file(file, (json.dumps({**data, "title": title}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), file)
        write_compose()
    logging.info("%s: settings changed", server.service)


def item_details(item):
    """The title and the size of a Workshop item, from Steam."""
    def ask(method, count, answer):
        with urlopen(f"{STEAM}{method}/v1/", urlencode({count: 1, "publishedfileids[0]": item}).encode(), timeout=15) as response:
            return json.loads(response.read(1 << 20))["response"][answer][0]

    try:
        details = ask("GetPublishedFileDetails", "itemcount", "publishedfiledetails")
        if details.get("result") != 1 or details.get("consumer_app_id") != QUAKE_LIVE:
            raise DockerError("There is no such item for Quake Live in the Steam Workshop")
        # The details of a collection look like those of a map.
        if ask("GetCollectionDetails", "collectioncount", "collectiondetails").get("children"):
            raise DockerError("This is a collection, add its maps one by one")
        title = "".join(filter(str.isprintable, str(details.get("title", "")))).strip()
        return title[:TEXT_LENGTH] or item, int(details["file_size"])
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise DockerError(f"Steam does not answer: {type(error).__name__}") from None


def filter_state(path):
    try:
        sample = json.loads(path.read_text(encoding="utf-8"))
        # A file left by a filter that does not run says nothing.
        return sample if sample.get("config") and abs(time.time() - sample["time"]) < 15 else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def ask_filter(path, seconds):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(1)
        client.sendto(f"pause {seconds}".encode(), str(path.with_suffix(".sock")))


@contextmanager
def filter_paused():
    """No new bans during a download. A pause that somebody else made stays as it is."""
    paused = {}
    for path in FILTER.glob("*.json"):
        sample = filter_state(path)
        if sample and not sample.get("paused_until"):
            try:
                ask_filter(path, PAUSE)
                paused[path] = time.time() + PAUSE
            except OSError as error:
                logging.warning("The filter is not paused: %s", error)
    if paused:
        logging.info("The filter is paused for a download")
        # It takes requests once a second.
        time.sleep(3)
    try:
        yield
    finally:
        for path, until in paused.items():
            sample = filter_state(path)
            if sample and abs((sample.get("paused_until") or 0) - until) < 10:
                try:
                    ask_filter(path, 0)
                    logging.info("The filter bans again")
                except OSError as error:
                    logging.warning("The pause of the filter goes on: %s", error)


def add_item(port, item):
    """Download a Workshop item and add it to a server. Its maps are chosen in the settings."""
    if not isinstance(item, str) or not ITEM.fullmatch(item):
        raise DockerError("Wrong ID of a Workshop item")
    server = servers()[port]
    if not (PROJECT / INSTANCES).is_dir():
        raise DockerError(f"{INSTANCES}/ is missing, install the service again")
    if item in workshop_ids(PROJECT / "workshop.txt") or item in (known["id"] for known in own_items(server)):
        raise DockerError("The server has this item already")
    enough_memory("a download from Steam")
    title, size = item_details(item)
    free = shutil.disk_usage(PROJECT).free
    if size > ITEM_SIZE or free < 2 * size + DISK:
        raise DockerError(f"The item is too large: {size >> 20} MB, {free >> 20} MB free on the disk")
    listed = workshop_ids(PROJECT / "workshop.txt")
    listed += [known["id"] for other in servers().values() for known in own_items(other) if known["id"] not in listed]
    error = None
    with filter_paused():
        try:
            # All of them: steamcmd writes the list of what there is anew.
            compose("run", "--rm", "--no-deps", "-T", "workshop", *dict.fromkeys(listed), item)
        except DockerError as failure:
            error = failure
    folder = steamapps(containers()) or volume()
    # The trouble may be with another item.
    if not folder or not any(item_folder(folder, item).glob("*")):
        raise error or DockerError("Steam gave no files")
    maps = item_maps(folder, item)
    if not maps:
        raise DockerError(f"There are no maps in {title}")
    with FILES:
        change_items(server, [*own_items(server), dict(id=item, title=title, maps=maps)])
    logging.info("%s: Workshop item %s added", server.service, item)


def volume():
    """The folder of the downloads if no container of a game server tells it."""
    filters = {"label": [f"com.docker.compose.project.working_dir={PROJECT}"]}
    found = docker("GET", "/containers/json?all=1&filters=" + quote(json.dumps(filters)), timeout=10)
    names = {container["Labels"].get("com.docker.compose.project") for container in found}
    for name in filter(None, names):
        try:
            return docker("GET", f"/volumes/{quote(name)}_steamapps", timeout=10)["Mountpoint"]
        except DockerError:
            pass
    return None


def change_items(server, items):
    path = own_folder(server) / "workshop.txt"
    data = (json.dumps(items, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_file(path.with_suffix(".json"), data, PROJECT / "workshop.txt")
    if not path.exists():
        write_file(path, (PROJECT / "workshop.txt").read_bytes(), PROJECT / "workshop.txt")
    write_compose()


def remove_item(port, item):
    """The files stay on the disk, the players do not download them any more."""
    server = servers()[port]
    with FILES:
        items, values = own_items(server), current(server)
        gone = next((known for known in items if known["id"] == item), None)
        if not gone:
            raise DockerError("The server does not have this item")
        others = {name for known in items if known is not gone for name in known["maps"]}
        used = ({*values["maps"], values["start"]} & set(gone["maps"])) - others if values else set()
        if used:
            raise DockerError(f"First save the settings without these maps: {', '.join(sorted(used))}")
        change_items(server, [known for known in items if known is not gone])
    logging.info("%s: Workshop item %s removed", server.service, item)


def new_settings(target, form, database):
    """secret.cfg of a new server: that of another one or the example, with the form in it."""
    source = servers()[form["source"]] if form.get("source") else None
    origin = settings(source) if source else PROJECT / FOLDER / form["mode"] / "secret.cfg.example"
    if not origin.is_file():
        raise DockerError(f"{origin.relative_to(PROJECT).as_posix()} is missing, there is nothing to copy")
    owner = origin.stat()
    text = origin.read_bytes().decode("utf-8", "surrogateescape")
    if source and source.mode != form["mode"]:
        # The first map of another mode names its factory, its rules do not fit either.
        for cvar in (START, IDLE_MAP, PLAYING, *rules.CVARS):
            text = cut(text, cvar)
    for key, cvar in TEXTS.items():
        value = form[key].strip()
        # Without a line of its own the server keeps the default.
        if value or get(text, cvar) is not None:
            text = put(text, cvar, value)
    for key, cvar in PASSWORDS.items():
        if key in form:
            text = put(text, cvar, form[key])
    text = put(text, "qlx_owner", form["owner"])
    if form["join"] or get(text, "g_password") is not None:
        text = put(text, "g_password", form["join"])
    # The default stays in autoexec.cfg, where an update of the project can change it.
    if form["slots"] != slots(form["mode"]) or get(text, "sv_maxClients") is not None:
        text = put(text, "sv_maxClients", form["slots"])
    # server.cfg of the mode names the database of the server in compose.yml.
    text = put(text, "qlx_redisDatabase", database)
    # Closed to others until it gets the owner and the mode of the original.
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with open(descriptor, "wb") as file:
        file.write(text.encode("utf-8", "surrogateescape"))
    # In a project of root the example would have to be open to everybody for the game to read it.
    mine = owner.st_uid == 0
    os.chown(target, *((GAMER, GAMER) if mine else (owner.st_uid, owner.st_gid)))
    os.chmod(target, 0o600 if mine else owner.st_mode & 0o777)


def deleted():
    """[(port, server)] of the deleted ones, the latest first."""
    folder = PROJECT / INSTANCES / DELETED
    # The names end with the time.
    paths = sorted(folder.glob("*-*"), key=lambda path: path.name.rpartition("-")[2], reverse=True)
    return list(filter(None, map(instance, paths)))


def vacant(numbers, used, left):
    """A number nobody has had, or else the one left the longest ago."""
    free = [number for number in numbers if number not in used]
    if not free:
        raise DockerError(f"No room for one more server, there are {len(numbers)} places")
    # In `left` the latest come first.
    return next((number for number in free if number not in left), None) or max(free, key=left.index)


def enough_memory(purpose="one more server"):
    try:
        text = Path("/proc/meminfo").read_text(encoding="ascii")
    except OSError:
        return
    available = int(re.search(r"^MemAvailable:\s+(\d+) kB", text, re.M)[1]) // 1024
    if available < MEMORY:
        raise DockerError(f"Not enough memory for {purpose}: {available} MB available, {MEMORY} MB needed")


def create_server(form):
    """Write the files of a new server and return its port. Nothing is left after a failure."""
    check_form(form)
    enough_memory()
    with FILES:
        listed, gone = present(containers()), deleted()
        title = form["title"].strip()
        if title.lower() in (server.title.lower() for server in listed.values()):
            raise DockerError(f"There is a server called {title} already")
        port = vacant(PORTS, listed, [port for port, _ in gone])
        bases = [server.database for _, server in gone]
        database = vacant(DATABASES, [server.database for server in listed.values()], bases)
        if database in bases:
            # Bans and permissions of a server deleted long ago are not for this one.
            compose("exec", "-T", "redis", "redis-cli", "-n", str(database), "FLUSHDB")
        parent = PROJECT / INSTANCES
        folder, owner = parent / f"{form['mode']}-{port}", parent.stat()
        folder.mkdir()
        try:
            os.chown(folder, owner.st_uid, owner.st_gid)
            os.chmod(folder, 0o755)
            new_settings(folder / "secret.cfg", form, database)
            data = dict(port=port, mode=form["mode"], title=title, database=database)
            (folder / "instance.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chown(folder / "instance.json", owner.st_uid, owner.st_gid)
            write_compose()
        except BaseException:
            shutil.rmtree(folder)
            write_compose()
            raise
    logging.info("%s: created%s", folder.name, f" from {servers()[form['source']].service}" if form.get("source") else "")
    return port


def delete_server(port, container):
    server = instances().get(port)
    if not server:
        raise DockerError("Only a server made in the panel can be deleted")
    if container and container["State"] not in ("exited", "created", "dead"):
        raise DockerError("Stop the server first")
    if container:
        docker("DELETE", f"/containers/{container['Id']}")
    with FILES:
        folder, parent = PROJECT / server.folder, PROJECT / INSTANCES / DELETED
        owner = folder.parent.stat()
        parent.mkdir(exist_ok=True)
        os.chown(parent, owner.st_uid, owner.st_gid)
        folder.rename(parent / f"{server.service}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
        write_compose()


def image():
    # The tag is changed there, for all the servers.
    return re.search(r"^x-ql-image: &ql-image (\S+)$", (PROJECT / "compose.yml").read_text(encoding="utf-8"), re.M)[1]


def compose_services():
    """The servers made in the panel as services of Docker Compose, like those in compose.yml."""
    services = {}
    for port, server in instances().items():
        mode = PROJECT / FOLDER / server.mode
        files = {"access.txt": PROJECT / "access.txt", "autoexec.cfg": mode / "autoexec.cfg", "secret.cfg": settings(server),
                 "server.cfg": mode / "server.cfg", "mappool.txt": pool_file(server), "workshop.txt": workshop_file(server),
                 **{f"scripts/{path.name}": path for path in sorted(mode.glob("*.factories"))}}
        services[server.service] = dict(
            image=image(), profiles=["instances", "all"], restart="unless-stopped",
            # Rcon is for the host itself unless .env says otherwise: a client that leaves
            # at a wrong moment can hang the game.
            ports=[f"{port}:{port}/udp", f"{port}:{port}/tcp", f"${{RCON_BIND:-127.0.0.1}}:{port + 1000}:{port + 1000}"],
            environment=["MONITORING=${MONITORING:-0}", f"NET_PORT={port}"], logging=dict(driver="json-file", options={"max-size": "10m", "max-file": "3"}),
            volumes=["players:/run/ql-players", "./minqlx-plugins:/home/steam/ql/minqlx-plugins:ro",
                     "steamapps:/home/steam/ql/steamapps:ro",
                     *(f"./{path.relative_to(PROJECT).as_posix()}:{GAME}/{name}:ro" for name, path in files.items())],
            depends_on=dict(workshop=dict(condition="service_completed_successfully"), redis=dict(condition="service_started")))
    # A server of compose.yml takes from here only what it has of its own.
    for port, server in servers().items():
        own = [path for path in (own_pool(server), own_workshop(server)) if path.is_file()]
        if server.database is None and own:
            services[server.service] = dict(volumes=[f"./{path.relative_to(PROJECT).as_posix()}:{GAME}/{path.name}:ro" for path in own])
        for name, label, value in (("SERVERSTARTUP", START_LABEL, first_map(server)), ("QLX_PLUGINS", PLUGINS_LABEL, plugin_list(server))):
            if value:
                service = services.setdefault(server.service, {})
                service["environment"] = [*service.get("environment", ()), f"{name}={value}"]
                service.setdefault("labels", {})[label] = value
    if (PROJECT / INSTANCES / "workshop.txt").is_file():
        services["workshop"] = dict(volumes=[f"./{INSTANCES}/workshop.txt:/workshop.txt:ro"])
    return services


def write_compose():
    """instances/compose.json, which Compose reads after compose.yml."""
    with FILES:
        path = PROJECT / INSTANCES / COMPOSE
        if not path.parent.is_dir():
            return
        follow_project()
        text = json.dumps(dict(services=compose_services()), indent=2) + "\n"
        if read_settings(path) == text:
            return
        owner, temp = path.parent.stat(), path.with_suffix(".tmp")
        temp.write_text(text, encoding="utf-8")
        os.chown(temp, owner.st_uid, owner.st_gid)
        os.replace(temp, path)


def environment():
    """Compose has to know the servers made in the panel, whether .env names their file or not."""
    files = os.environ.get("COMPOSE_FILE") or dotenv("COMPOSE_FILE")
    files = files.split(":") if files else [name for name in ("compose.yml", "compose.override.yml") if (PROJECT / name).is_file()]
    extra = f"{INSTANCES}/{COMPOSE}"
    if (PROJECT / extra).is_file() and extra not in files:
        files.append(extra)
    return {**os.environ, "COMPOSE_FILE": ":".join(files)}


def compose(*arguments):
    try:
        result = subprocess.run(["docker", "compose", "--progress", "quiet", *arguments],
                                cwd=PROJECT, env=environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, errors="replace", timeout=COMPOSE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise DockerError("docker compose did not finish in an hour") from None
    except OSError as error:
        raise DockerError(f"Cannot run docker compose: {error}") from None
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise DockerError(lines[-1] if lines else f"docker compose failed with code {result.returncode}")


def outdated(container, server):
    """Whether the container has another image, first map, plugins or other lists than it should:
    only a new one helps."""
    labels = container["Labels"]
    if (labels.get(START_LABEL), labels.get(PLUGINS_LABEL), container["Image"]) != (first_map(server), plugin_list(server), image()):
        return True
    wanted = {f"{GAME}/mappool.txt": pool_file(server), f"{GAME}/workshop.txt": workshop_file(server)}
    return any(mount.get("Destination") in wanted and os.path.realpath(mount["Source"]) != os.path.realpath(wanted[mount["Destination"]])
               for mount in container.get("Mounts") or ())


def endless_log(container):
    """Whether Docker keeps the log of a container without a limit, as it did before compose.yml
    set one. Only a new container gets it."""
    config = ((docker("GET", f"/containers/{container['Id']}/json", timeout=10) or {}).get("HostConfig") or {}).get("LogConfig") or {}
    return config.get("Type") == "json-file" and "max-size" not in (config.get("Config") or {})


def saved_at(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


# {container: when it was started}, asked again only if a file looks newer.
STARTED = {}


def changed(container, server):
    """Whether a running server does not have its present settings yet."""
    if container["State"] != "running":
        return False
    if outdated(container, server):
        return True
    latest = max(map(saved_at, (settings(server), pool_file(server), workshop_file(server))))
    if latest > STARTED.get(container["Id"], 0):
        text = docker("GET", f"/containers/{container['Id']}/json", timeout=10)["State"]["StartedAt"]
        # Whole seconds: a file saved in the second of the start counts as read.
        STARTED[container["Id"]] = datetime.fromisoformat(text[:19] + "+00:00").timestamp() + 1
    return latest > STARTED[container["Id"]]


def compose_up(server, recreate=False):
    """Create the container of a server that has none yet, or a new one instead of it. The
    containers of the others are left alone."""
    # Docker would silently make a directory in place of a missing file.
    for name in ("access.txt", f"{server.folder}/secret.cfg"):
        if not (PROJECT / name).is_file():
            raise DockerError(f"{name} is missing, copy it from {name}.example")
    write_compose()
    # A first start runs steamcmd too, whose own update alone looks like a flood.
    with nullcontext() if recreate and has_image() else filter_paused():
        compose("up", "-d", *(("--no-deps", "--force-recreate") if recreate else ("--no-recreate",)), server.service)


def has_image():
    try:
        docker("GET", f"/images/{image()}/json", timeout=10)
        return True
    except (DockerError, OSError):
        return False


def perform(action, port):
    container = containers().get(port)
    if action == "delete":
        delete_server(port, container)
        return
    if action == "start" and not (container and container["State"] == "running"):
        enough_memory()
    if not container:
        if action != "stop":
            compose_up(servers()[port])
        return
    write_compose()
    if action != "stop" and (outdated(container, servers()[port]) or endless_log(container)):
        compose_up(servers()[port], recreate=True)
        return
    path = f"/containers/{container['Id']}"
    if action == "stop":
        # Containers made before compose.yml got this policy have "always", with which
        # Docker would start the server at the next boot.
        docker("POST", path + "/update", {"RestartPolicy": {"Name": "unless-stopped"}})
    docker("POST", f"{path}/{action}")


def docker_time(nanoseconds):
    return f"{nanoseconds // 10**9}.{nanoseconds % 10**9:09d}"


def docker_events(since):
    """Ends of the game servers as they happen, beginning with those after `since`."""
    filters = {"type": ["container"], "event": ["kill", "die"],
               "label": [f"com.docker.compose.project.working_dir={PROJECT}", "com.docker.compose.oneoff=False"]}
    # Hours may pass between two events.
    connection = DockerConnection("docker", timeout=None)
    try:
        connection.request("GET", f"/events?since={docker_time(since)}&filters=" + quote(json.dumps(filters)))
        response = connection.getresponse()
        if response.status >= 400:
            raise DockerError(f"HTTP {response.status}")
        while True:
            event = response.readline()
            if not event:
                return
            yield json.loads(event)
    except (OSError, HTTPException, ValueError) as error:
        raise DockerError(f"Docker is unavailable: {error}") from None
    finally:
        connection.close()


def log_text(data):
    """The text of a log from the Docker API: each piece has a header of 8 bytes with its size."""
    pieces, start = [], 0
    while start + 8 <= len(data):
        end = start + 8 + int.from_bytes(data[start + 4:start + 8], "big")
        pieces.append(data[start + 8:end])
        start = end
    return b"".join(pieces).decode("utf-8", "replace")


def passwords(service):
    """All that are in the config of a server."""
    config = next((read_settings(settings(server)) for server in servers().values() if server.service == service), None) or ""
    return [get(config, cvar) for cvar in (*PASSWORDS.values(), "g_password")]


def read_log(container, service, count, until=""):
    """The last lines worth reading and how many refused logins were among them."""
    secrets, tail = passwords(service), count
    while True:
        lines = logs.split(log_text(docker("GET", f"/containers/{container}/logs?stdout=1&stderr=1&timestamps=1&tail={tail}{until}", raw=True)))
        result, denied = logs.tidy(lines, secrets)
        if len(result) >= count or len(lines) < tail or tail >= LOG_SEARCH:
            return result[-count:], denied
        tail = min(tail * 10, LOG_SEARCH)


def save_crash(container, service, code, moment):
    """The end of the log of a crashed server, up to the crash. `moment` is in nanoseconds."""
    # Docker has started the server again by now, the new lines are not needed.
    text = "\n".join(read_log(container, service, CRASH_LINES, f"&until={docker_time(moment)}")[0]) + "\n"
    folder = PROJECT / CRASHES
    when = time.gmtime(moment // 10**9)
    path = folder / f"{time.strftime('%Y%m%dT%H%M%SZ', when)}-{service}.log"
    header = f"{service} crashed at {time.strftime('%Y-%m-%d %H:%M:%S', when)} UTC, exit code {code}\n\n"
    # Names and addresses of players are in there: only for the owner of the project.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with open(descriptor, "wb") as file:
        file.write((header + text).encode("utf-8"))
    owner = folder.stat()
    os.chown(path, owner.st_uid, owner.st_gid)
    for old in sorted(folder.glob("*Z-*.log"))[:-CRASH_FILES]:
        old.unlink()
    return path


def crash_list():
    """The saved logs, the latest first."""
    ports, result = {server.service: port for port, server in servers().items()}, []
    for path in (PROJECT / CRASHES).glob("*Z-*.log"):
        name = CRASH_NAME.fullmatch(path.name)
        if name:
            moment = datetime.strptime(name[1] + "+0000", "%Y%m%dT%H%M%SZ%z").timestamp()
            result.append(dict(name=path.name, time=int(moment), port=ports.get(name[2])))
    return sorted(result, key=lambda crash: -crash["time"])


def databases(listed):
    """{number of the Redis database: ports of the servers that use it}. secret.cfg is stronger."""
    result = {}
    for port, server in listed.items():
        texts = read_settings(settings(server)), read_settings(PROJECT / FOLDER / server.mode / "server.cfg")
        # Another Redis is out of reach.
        if next(filter(None, (get(text or "", "qlx_redisAddress") for text in texts)), "redis") == "redis":
            result.setdefault(number(texts, "qlx_redisDatabase", 0), []).append(port)
    return result


def redis_address():
    """The address of the container: its port is open to the other containers and the host only."""
    labels = [f"com.docker.compose.project.working_dir={PROJECT}", "com.docker.compose.service=redis", "com.docker.compose.oneoff=False"]
    found = docker("GET", "/containers/json?filters=" + quote(json.dumps({"label": labels})), timeout=10)
    networks = [network for container in found for network in container["NetworkSettings"]["Networks"].values()]
    address = next((network["IPAddress"] for network in networks if network.get("IPAddress")), None)
    if not address:
        raise DockerError("Redis is not running, start a server first")
    return address


def write_access(directory, text):
    """In place: the containers have this very file mounted, another one with its name would not reach them."""
    temp = directory / "access.new"
    temp.unlink(missing_ok=True)
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(text.encode("utf-8", "surrogateescape"))
    try:
        outside(["cp", "--no-preserve=all", str(temp), str(PROJECT / "access.txt")], timeout=30)
    finally:
        temp.unlink(missing_ok=True)


def change_people(directory, form):
    """Carry out a request about a player. Returns what the journal has to tell, None for a mere look,
    and the present list."""
    listed = present(containers())
    bases, access = databases(listed), read_settings(PROJECT / "access.txt") or ""
    owners = {port: get(read_settings(settings(server)) or "", "qlx_owner") or "" for port, server in listed.items()}
    action, done = form.get("do"), None
    with people.Redis(redis_address()) as redis:
        if action == "ban":
            people.ban(redis, form, bases, owners)
            done = [form["seconds"], form["reason"].strip()]
        elif action == "unban":
            people.unban(redis, form, bases)
            # The game has a ban of its own.
            if form.get("role") == "" and people.roles(access).get(form["steam"]) == "ban":
                write_access(directory, people.with_role(access, form["steam"], ""))
            done = []
        elif action == "rights":
            if form.get("role") is not None and form["role"] not in people.ROLES:
                raise people.PeopleError("Unknown role")
            people.check(form, bases)
            if form.get("level") is not None:
                people.set_level(redis, form, bases)
            if form.get("role") is not None and people.roles(access).get(form["steam"], "") != form["role"]:
                write_access(directory, people.with_role(access, form["steam"], form["role"]))
            done = [form.get("level"), form.get("role")]
        elif action != "list":
            raise people.PeopleError("Unknown request")
        found = people.listing(redis, bases, owners, read_settings(PROJECT / "access.txt") or "")
    return done, dict(people=found, ports=sorted(port for ports in bases.values() for port in ports), shared=[ports for ports in bases.values() if len(ports) > 1])


def log_for_panel(form):
    """(text, refused logins) of the present log of a server or of a saved one."""
    if "crash" in form:
        name = form["crash"]
        path = PROJECT / CRASHES / str(name)
        if not isinstance(name, str) or not CRASH_NAME.fullmatch(name) or not path.is_file():
            raise DockerError("There is no such log")
        lines, denied = logs.tidy(logs.split(path.read_text(encoding="utf-8", errors="replace")), passwords(CRASH_NAME.fullmatch(name)[2]))
    else:
        port = form.get("port")
        if type(port) is not int or port not in servers():
            raise DockerError("Unknown server")
        container = containers().get(port)
        if not container:
            raise DockerError("The server has not been started yet")
        lines, denied = read_log(container["Id"], servers()[port].service, LOG_LINES)
    return logs.shown(lines), denied


class Crashes:
    """Saves the log when a server ends by itself with an error. `report` gets its port and the time."""

    def __init__(self, report=lambda port, moment: None):
        self.report = report
        self.since = time.time_ns()
        self.killed, self.last = set(), {}
        self.error = None

    def handle(self, event):
        self.since = event["timeNano"] + 1
        container, details = event["Actor"]["ID"], event["Actor"]["Attributes"]
        service, code = details.get("com.docker.compose.service"), details.get("exitCode")
        if service not in (server.service for server in servers().values()):
            return
        if event["Action"] == "kill":
            # `docker stop` and `docker restart`: the image sets SIGKILL for them. A server
            # killed for lack of memory has the same exit code, but not this event.
            if details.get("signal") == "9":
                self.killed.add(container)
            return
        if event["Action"] != "die":
            return
        by_hand = container in self.killed
        self.killed.discard(container)
        if by_hand or code == "0":
            return
        previous, self.last[service] = self.last.get(service), event["timeNano"]
        if previous and event["timeNano"] - previous < CRASH_ROW * 10**9:
            logging.warning("%s crashed again, exit code %s", service, code)
            return
        self.report(next(port for port, server in servers().items() if server.service == service), event["timeNano"] // 10**9)
        try:
            path = save_crash(container, service, code, event["timeNano"])
            logging.warning("%s crashed, exit code %s, log: %s", service, code, path)
        except (DockerError, OSError) as error:
            logging.error("%s crashed, exit code %s, the log is not saved: %s", service, code, error)

    def watch(self):
        """In a thread of its own. After a break it asks Docker for what it has missed."""
        while True:
            try:
                for event in docker_events(self.since):
                    self.error = None
                    self.handle(event)
            except DockerError as error:
                if self.error != str(error):
                    logging.warning("Crashes are not watched: %s", error)
                self.error = str(error)
            except Exception:
                logging.exception("Crashes: an event is skipped")
            time.sleep(RETRY)


class Control:
    def __init__(self, directory, gid):
        self.directory, self.gid = directory, gid
        self.lock = threading.RLock()
        self.queue = SimpleQueue()
        self.busy, self.rebooting = {}, False
        self.log = deque(maxlen=20)
        self.error = None
        # What became of the last form of a new server and of the last changes: {request, port, error}.
        self.created = self.saved = None
        # The same of the last Workshop item, and the one that is being downloaded: {port, id, time}.
        self.loaded = self.loading = None
        self.geoblock = Geoblock(PROJECT, directory, gid, filter_paused)
        self.shield = Shield(PROJECT, self.occupied, enough_memory, self.host_action)
        self.reading, self.asking = threading.Lock(), threading.Lock()
        self.upkeep = Upkeep(PROJECT, gid, lambda: dotenv("UPDATE_CHECK") != "0", self.occupied, self.host_action)

    def request(self, data):
        """Accept one request. Everything unknown and everything about a busy server is ignored."""
        action, _, rest = data.decode("utf-8", "replace").partition(" ")
        if self.rebooting:
            return
        if action not in ("upkeep", "log") and self.upkeep.updating():
            # This service is about to restart, the work would be cut off.
            return
        if action in ("create", "geoblock", "upkeep", "log", "people", "whitelist", "shield", "host"):
            try:
                form = json.loads(rest)
            except ValueError:
                return
            if isinstance(form, dict):
                if action == "create":
                    self.create(form)
                elif action == "upkeep":
                    self.upkeep.request(form)
                elif action == "shield":
                    self.shield.request(form)
                elif action in ("people", "whitelist", "host"):
                    threading.Thread(target=getattr(self, action), args=(form,), daemon=True).start()
                elif action == "log":
                    # Docker may take a while. One at a time, the panel asks again.
                    if self.reading.acquire(blocking=False):
                        threading.Thread(target=self.read_log, args=(form,), daemon=True).start()
                else:
                    self.geoblock.request(form, self.host_action)
            return
        if action in ("settings", "workshop"):
            port, _, rest = rest.partition(" ")
            try:
                form = json.loads(rest)
            except ValueError:
                return
            if isinstance(form, dict) and port in map(str, servers()):
                (self.change if action == "settings" else self.workshop)(int(port), form)
            return
        if action not in ACTIONS or rest not in map(str, servers()):
            return
        self.accept(action, int(rest))

    def occupied(self):
        """What an update would cut off, None if nothing."""
        with self.lock:
            if self.rebooting:
                return "the reboot of the host"
            if self.busy:
                return f"{next(iter(self.busy.values()))[0]} {next(iter(self.busy))}"
            return "a download from the Workshop" if self.loading else "the geo-block" if self.geoblock.busy else "the filter" if self.shield.busy else None

    def read_log(self, form):
        """The answer is too long for the snapshot, it gets a file of its own."""
        text, denied, error = "", 0, None
        try:
            text, denied = log_for_panel(form)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("log: %s", error)
        try:
            self.write("log", dict(request=form.get("request"), time=time.time(), text=text, denied=denied, error=error))
        finally:
            self.reading.release()

    def people(self, form):
        """Look at the permissions and bans or change them. The answer is a file too."""
        with self.asking:
            since, done, answer, error = time.time(), None, {}, None
            try:
                done, answer = change_people(self.directory, form)
            except Exception as failure:
                error = str(failure)[:300] or type(failure).__name__
                logging.error("people: %s", error)
            if done is not None:
                # Servers with one database share the bans and the levels.
                ports, steam = sorted({*form["ports"], *(port for group in answer["shared"] if set(group) & set(form["ports"]) for port in group)}), form["steam"]
                with self.lock:
                    self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=ports[0] if len(ports) == 1 else None, action=form["do"],
                                         error=None, steam=steam, name=answer["people"].get(steam, {}).get("name") or people.clean(str(form.get("name") or "")) or steam,
                                         ports=ports, details=done))
            self.write("people", dict(answer, request=form.get("request"), time=time.time(), error=error))

    def whitelist(self, form):
        """The same for the whitelist of the filter."""
        with self.asking:
            since, done, answer, error = time.time(), False, {}, None
            try:
                done = whitelist.change(self.directory, form)
                answer = whitelist.listing()
            except Exception as failure:
                error = str(failure)[:300] or type(failure).__name__
                logging.error("whitelist: %s", error)
            if done:
                # The journal of the panel keeps no addresses.
                logging.info("whitelist: %s %s", form["do"], form["address"])
                self.host_action(f"white-{form['do']}", since, None)
            self.write("whitelist", dict(answer, request=form.get("request"), time=time.time(), error=error))

    def hindrance(self):
        """What a reboot would cut off, None if nothing."""
        upkeep = self.upkeep.busy
        return self.occupied() or ("the update" if self.upkeep.updating() else f"the {upkeep['action']}" if upkeep else None)

    def host(self, form):
        """Changes of the host itself. The form may hold a password, never log it."""
        reboot = form.keys() - {"request"} == {"reboot"} and form["reboot"] is True
        with self.asking:
            since, error = time.time(), None
            try:
                if reboot:
                    with self.lock:
                        work = self.hindrance()
                        if work:
                            raise host.HostError(f"The service is busy: {work}. Try again when it is done")
                        self.rebooting = True
                elif form.keys() - {"request"} == {"password"}:
                    host.set_password(PROJECT, form["password"])
                else:
                    raise host.HostError("Unknown request")
            except Exception as failure:
                error = str(failure)[:300] or type(failure).__name__
                logging.error("host: %s", error)
            else:
                logging.info("The host reboots, requested by the panel" if reboot else "The password of the panel is changed")
            if reboot or not error:
                # Nobody may be waiting for the answer to a planned reboot, the journal tells.
                self.host_action("reboot" if reboot else "password", since, error)
            self.write("host", dict(request=form.get("request"), time=time.time(), error=error))
        if reboot and not error:
            self.reboot()

    def reboot(self):
        # The panel has to store the entry of the journal: this one is gone with the service.
        time.sleep(host.NOTICE)
        since = time.time()
        try:
            host.reboot()
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("reboot: %s", error)
            self.host_action("reboot", since, error)
        finally:
            self.rebooting = False

    def crashed(self, port, moment):
        with self.lock:
            self.log.append(dict(id=time.time_ns(), time=moment, end=moment, port=port, action="crash", error=None))

    def host_action(self, action, since, error):
        """Something finished that belongs to no server."""
        with self.lock:
            self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=None, action=action, error=error))

    def accept(self, action, port):
        with self.lock:
            if port in self.busy:
                return
            self.busy[port] = action, time.time()
        logging.info("%s %s: requested by the panel", action, port)
        self.queue.put((action, port))

    def create(self, form):
        """Write the settings at once, the panel waits for the answer. The start may take long."""
        since, port, error = time.time(), None, None
        # The panel recognizes its request by this.
        request = form.pop("request", None)
        try:
            port = create_server(form)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            # Without the form: it may hold passwords.
            logging.error("create: %s", error)
        with self.lock:
            self.created = dict(request=request if isinstance(request, str) else None, port=port, error=error)
            if port:
                self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=port, action="create", error=None))
        if port:
            self.accept("start", port)

    def change(self, port, form):
        """Write the new settings at once. The game reads them at its next start."""
        since, error, request = time.time(), None, form.pop("request", None)
        try:
            change_settings(port, form)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            # Without the form: it may hold passwords.
            logging.error("settings %s: %s", port, error)
        with self.lock:
            self.saved = dict(request=request if isinstance(request, str) else None, port=port, error=error)
            if not error:
                self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=port, action="settings", error=None))

    def workshop(self, port, form):
        """Add or remove a Workshop item. A download takes long, it gets a thread of its own."""
        request, item = form.get("request"), form.get("add")
        if form.keys() == {"request", "remove"}:
            self.finish_item("remove", port, request, form["remove"])
        elif form.keys() == {"request", "add"}:
            with self.lock:
                if self.loading:
                    self.loaded = dict(request=request, port=port, error="Another download is not over yet")
                    return
                self.loading = dict(port=port, id=str(item)[:12], time=time.time())
            threading.Thread(target=self.finish_item, args=("add", port, request, item), daemon=True).start()

    def finish_item(self, action, port, request, item):
        since, error = time.time(), None
        try:
            {"add": add_item, "remove": remove_item}[action](port, item)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("workshop %s: %s", port, error)
        with self.lock:
            if action == "add":
                self.loading = None
            self.loaded = dict(request=request if isinstance(request, str) else None, port=port, error=error)
            self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=port, action="workshop", error=error))

    def work(self):
        """One request after another, in a thread of its own."""
        while True:
            self.carry_out(*self.queue.get())

    def carry_out(self, action, port):
        error = None
        try:
            perform(action, port)
            logging.info("%s %s: done", action, port)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("%s %s: %s", action, port, error)
        with self.lock:
            _, since = self.busy.pop(port)
            self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=port, action=action, error=error))
        self.publish()

    def publish(self):
        with self.lock:
            try:
                found = containers()
                listed = present(found)
                states = {port: found[port]["State"] if port in found else "missing" for port in listed}
                folder = steamapps(found)
                late = [port for port in listed if port in found and settings(listed[port]).is_file() and changed(found[port], listed[port])]
                self.error = None
            except DockerError as error:
                states, listed, late, folder = {}, present({}), [], None
                if self.error != str(error):
                    logging.warning("%s", error)
                self.error = str(error)
            snapshot = dict(version=1, time=time.time(), states=states, busy=self.busy, log=list(self.log),
                            servers=[dict(port=port, title=server.title, mode=server.mode, deletable=server.database is not None)
                                     for port, server in listed.items()],
                            settings={port: settings(server).is_file() for port, server in listed.items()},
                            new=offer(listed), created=self.created, saved=self.saved, changed=late,
                            current={port: values for port, server in listed.items() for values in [current(server)] if values},
                            maps=known_maps(folder), loading=self.loading, loaded=self.loaded, geoblock=self.geoblock.state(),
                            upkeep=self.upkeep.state(), crashes=crash_list(), people=True, whitelist=whitelist.CONFIG.is_file(), shield=self.shield.state(),
                            host=dict(host.state(), busy=self.hindrance(), rebooting=self.rebooting))
            self.write("servers", snapshot)

    def write(self, name, data):
        """A file for the panel, closed to others."""
        temp = self.directory / f"{name}.tmp"
        try:
            temp.unlink(missing_ok=True)
            with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False)
            os.chown(temp, -1, self.gid)
            os.chmod(temp, 0o640)
            os.replace(temp, self.directory / f"{name}.json")
        except OSError:
            logging.exception("Cannot publish the state")

    def serve(self):
        path = self.directory / "control.sock"
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
            control.bind(str(path))
            os.chown(path, -1, self.gid)
            os.chmod(path, 0o660)
            control.settimeout(INTERVAL)
            threading.Thread(target=self.work, daemon=True).start()
            threading.Thread(target=Crashes(self.crashed).watch, daemon=True).start()
            try:
                while True:
                    self.publish()
                    try:
                        self.request(control.recv(REQUEST_SIZE))
                    except socket.timeout:
                        pass
            finally:
                # The panel hides the buttons.
                path.unlink(missing_ok=True)
                for name in ("servers.json", "log.json", "people.json", "whitelist.json", "host.json"):
                    (self.directory / name).unlink(missing_ok=True)


def dotenv(name):
    """A value from .env, an empty string if there is none."""
    try:
        lines = (PROJECT / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ""
    return next((line.partition("=")[2].strip().strip("\"'") for line in reversed(lines) if line.startswith(name + "=")), "")


def monitor_gid():
    """The group of the panel: MONITOR_GID in .env, as in monitor/compose.1.yml."""
    return int(dotenv("MONITOR_GID") or 1000)


def run():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    signal.signal(signal.SIGTERM, lambda *args: sys.exit())
    RUN.mkdir(mode=0o755, exist_ok=True)
    # An update of the project may have changed the image or the files of a mode.
    write_compose()
    Control(RUN, monitor_gid()).serve()


def install():
    owner, folders = PROJECT.stat(), {PROJECT / CRASHES: 0o700, PROJECT / INSTANCES: 0o755}
    for folder, mode in folders.items():
        if not folder.exists():
            folder.mkdir(mode=mode)
            os.chown(folder, owner.st_uid, owner.st_gid)
    # The container of the panel has it mounted.
    backup.folder(PROJECT, monitor_gid())
    # The leading minus: a missing directory is no error.
    writable = " ".join(f'"-{folder}"' for folder in [*folders, PROJECT / FOLDER, PROJECT / "geoblock", PROJECT / backup.FOLDER, PROJECT / host.FOLDER])
    UNIT_FILE.write_text(f"""\
[Unit]
Description=Quake Live servers: start, stop and restart from the monitoring panel
Documentation=file://{PROJECT}/monitor/README.md
After=docker.service
Wants=docker.service

[Service]
ExecStart=/usr/bin/python3 -B "{PROJECT}/control/control.py" run
WorkingDirectory={PROJECT}
Restart=on-failure
RestartSec=5
# The container of the panel has this directory mounted, it must not be replaced.
RuntimeDirectory=qlds-control
RuntimeDirectoryPreserve=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
# For the logs of crashes, the servers made in the panel, the settings of all and of the geo-block, the backups, the password of the panel.
ReadWritePaths={writable}
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
""", encoding="utf-8")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", UNIT], check=True)
    # Also applies a new version of this file.
    subprocess.run(["systemctl", "restart", UNIT], check=True)
    print(f"Installed: {UNIT}, group {monitor_gid()}. Whoever knows the password of the panel can now stop, change, create and delete servers, set the geo-block and the whitelist of the filter, install the filter, change this password, download a backup with the passwords, update the project and reboot the host.")


def uninstall():
    subprocess.run(["systemctl", "disable", "--now", UNIT], check=False)
    UNIT_FILE.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    print(f"Uninstalled: {UNIT}. The servers stay as they are.")


def status():
    subprocess.run(["systemctl", "--no-pager", "--lines=5", "status", UNIT], check=False)
    found = containers()
    for port, server in present(found).items():
        print(f"{port}  {server.service:<24} {found[port]['Status'] if port in found else 'not created'}")


def paused(command):
    """Run a command that downloads something: the filter would ban its source."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with filter_paused():
        return subprocess.run(command, check=False).returncode


def main():
    if sys.argv[1:2] == ["paused"] and sys.argv[2:] and os.geteuid() == 0:
        sys.exit(paused(sys.argv[2:]))
    commands = {"run": run, "install": install, "uninstall": uninstall, "status": status}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("Usage: sudo python3 control/control.py install|uninstall|status|paused COMMAND ...")
    if os.geteuid() != 0:
        sys.exit(f"Run as root: sudo python3 control/control.py {sys.argv[1]}")
    try:
        commands[sys.argv[1]]()
    except (DockerError, subprocess.CalledProcessError) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
