#!/usr/bin/env python3
"""Lets the monitoring panel start, stop and restart the game servers.

The panel runs in a container without access to Docker, which would amount to root
on the host. This service runs on the host instead. It takes requests such as
"restart 27960" from a local socket, for the game servers of this project only, and
publishes their state next to the socket. "create 27962 {...}" first writes secret.cfg
for a server that has none, from the form of the panel and, if asked, the settings of
another server. The panel gets the names in these files, but never the passwords.

When a server crashes, the end of its log is saved to crashes/ in the project: the log
that Docker keeps is lost as soon as the container is created again.

    sudo python3 control/control.py install     # start now and at every boot
    sudo python3 control/control.py status
    sudo python3 control/control.py uninstall   # the panel loses the buttons

No dependencies besides Python 3.8+ and Docker Compose.
"""
from collections import deque
from http.client import HTTPConnection, HTTPException
import json
import logging
import os
from pathlib import Path
from queue import SimpleQueue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import quote

# Game port: service in compose.yml. The panel knows the servers by port.
SERVERS = {27960: "ffa", 27961: "instagib_ffa_pql", 27962: "duel", 27963: "tdm", 27964: "ctf", 27965: "ca"}
# What the names of the servers call their modes.
MODES = {27960: "FFA", 27961: "Instagib", 27962: "Duel", 27963: "TDM", 27964: "CTF", 27965: "CA"}
ACTIONS = ("start", "stop", "restart")
PROJECT = Path(__file__).resolve().parents[1]
# A folder with the settings of every server, inside the project.
FOLDER = "servers"
RUN = Path("/run/qlds-control")
UNIT = "qlds-control.service"
UNIT_FILE = Path("/etc/systemd/system") / UNIT
INTERVAL = 2
# A request with the form of a new server.
REQUEST_SIZE = 4096
# What the form sets, by the names in the request.
TEXTS = {"name": "sv_hostname", "top": "qlx_serverBrandTopField", "bottom": "qlx_serverBrandBottomField", "tags": "sv_tags"}
PASSWORDS = {"rcon": "zmq_rcon_password", "stats": "zmq_stats_password", "private": "sv_privatePassword"}
TEXT_LENGTH = 64
# The first ends a value in a config, the game refuses all three in the public settings.
FORBIDDEN = set('"\\;')
# The first start of a server may download the image and the maps.
COMPOSE_TIMEOUT = 3600
# The logs of crashes, inside the project.
CRASHES = "crashes"
CRASH_LINES = 5000
CRASH_FILES = 50
# A server that cannot start crashes over and over, Docker waits up to a minute between
# the attempts. Only the first crash of such a row is saved.
CRASH_ROW = 120
RETRY = 5
# The game writes the rcon and stats passwords to its log.
SECRET_LINE = re.compile(r"zauth|password", re.I)


class DockerError(Exception):
    pass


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
    return {port: services[name] for port, name in SERVERS.items() if name in services}


def settings(port):
    return PROJECT / FOLDER / SERVERS[port] / "secret.cfg"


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


def rename(name, source, port):
    """The name of one server for another: the mode changes, without one it is added."""
    value, count = re.subn(rf"\b{MODES[source]}\b", MODES[port], name, flags=re.I)
    return value if count else f"{name} {MODES[port]}".strip()


def read_settings(path):
    try:
        return path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def slots(port):
    """The number of slots the project gives a server."""
    value = get(read_settings(PROJECT / FOLDER / SERVERS[port] / "autoexec.cfg") or "", "sv_maxClients")
    return int(value) if value and value.isdecimal() else 16


def forms():
    """What the panel offers for the servers without settings. No passwords."""
    known = {port: read_settings(settings(port)) for port in SERVERS if settings(port).is_file()}

    def draft(text, source, port):
        values = {key: "".join(c for c in get(text, cvar) or "" if c.isprintable() and c not in FORBIDDEN)
                  for key, cvar in TEXTS.items()}
        for key in ("name", "top"):
            values[key] = rename(values[key], source, port)
        values["tags"] = ",".join(t for t in values["tags"].split(",") if t.strip().lower() != MODES[source].lower())
        return {**{key: value[:TEXT_LENGTH] for key, value in values.items()}, "owner": get(text, "qlx_owner") or ""}

    return {port: dict(slots=slots(port), sources={source: draft(text, source, port) for source, text in known.items() if text})
            for port in SERVERS if port not in known}


def check_form(form):
    """The panel is trusted less than this service, so everything is checked here."""
    if not form.keys() <= {"source", "owner", "slots", "join", *TEXTS, *PASSWORDS}:
        raise DockerError("Unknown settings in the request")
    for key, cvar in TEXTS.items():
        value = form.get(key)
        if not isinstance(value, str) or len(value) > TEXT_LENGTH or not value.isprintable() or FORBIDDEN & set(value):
            raise DockerError(f"{cvar}: up to {TEXT_LENGTH} characters without quotes, semicolons and backslashes")
    if not form["name"].strip():
        raise DockerError("sv_hostname is empty")

    def password(key, cvar, shortest, longest):
        value = form.get(key)
        if not isinstance(value, str) or not re.fullmatch(rf"[!-~]{{{shortest},{longest}}}", value) or FORBIDDEN & set(value):
            raise DockerError(f"{cvar}: {shortest} to {longest} Latin letters, digits and signs "
                              "without spaces, quotes, semicolons and backslashes")

    if form.get("join") != "":
        password("join", "g_password", 1, 32)
    if form.keys() & PASSWORDS.keys():
        for key, cvar in PASSWORDS.items():
            password(key, cvar, 8, 64)
    elif form.get("source") is None:
        raise DockerError("Passwords are missing")
    if form.get("source") is not None and form["source"] not in list(SERVERS):
        raise DockerError("Unknown server to take the settings from")
    if not isinstance(form.get("owner"), str) or not re.fullmatch("7656119[0-9]{10}", form["owner"]):
        raise DockerError("qlx_owner must be a SteamID64")
    if type(form.get("slots")) is not int or not 2 <= form["slots"] <= 64:
        raise DockerError("sv_maxClients must be from 2 to 64")


def create_settings(port, form):
    """secret.cfg for a server that has none. An existing file is never changed."""
    check_form(form)
    source, target = form.get("source"), settings(port)
    origin = settings(source) if source else target.with_name("secret.cfg.example")
    if target.exists():
        raise DockerError(f"{FOLDER}/{SERVERS[port]}/secret.cfg exists already, it was not changed")
    if not origin.is_file():
        raise DockerError(f"{origin.relative_to(PROJECT).as_posix()} is missing, there is nothing to copy")
    owner = origin.stat()
    text = origin.read_bytes().decode("utf-8", "surrogateescape")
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
    if form["slots"] != slots(port) or get(text, "sv_maxClients") is not None:
        text = put(text, "sv_maxClients", form["slots"])
    # Closed to others until it gets the owner and the mode of the original.
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with open(descriptor, "wb") as file:
            file.write(text.encode("utf-8", "surrogateescape"))
        os.chown(target, owner.st_uid, owner.st_gid)
        os.chmod(target, owner.st_mode & 0o777)
    except BaseException:
        target.unlink()
        raise
    logging.info("%s/secret.cfg created%s", SERVERS[port], f" from {SERVERS[source]}" if source else "")


def compose_up(service):
    """Create a server that has no container yet. Existing containers are left alone."""
    # Docker would silently make a directory in place of a missing file.
    for name in ("access.txt", f"{FOLDER}/{service}/secret.cfg"):
        if not (PROJECT / name).is_file():
            raise DockerError(f"{name} is missing, copy it from {name}.example")
    try:
        result = subprocess.run(["docker", "compose", "--progress", "quiet", "up", "-d", "--no-recreate", service],
                                cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, errors="replace", timeout=COMPOSE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise DockerError("docker compose did not finish in an hour") from None
    except OSError as error:
        raise DockerError(f"Cannot run docker compose: {error}") from None
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise DockerError(lines[-1] if lines else f"docker compose failed with code {result.returncode}")


def perform(action, port, form=None):
    container = containers().get(port)
    if form is not None:
        create_settings(port, form)
    if not container:
        if action == "stop":
            return
        compose_up(SERVERS[port])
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


def without_passwords(text, service):
    config = read_settings(PROJECT / FOLDER / service / "secret.cfg") or ""
    lines = ["[a line with a password was here]" if SECRET_LINE.search(row) else row for row in text.splitlines()]
    text = "\n".join(lines) + "\n"
    for cvar in PASSWORDS.values():
        value = get(config, cvar)
        if value:
            text = text.replace(value, "***")
    return text


def save_crash(container, service, code, moment):
    """The end of the log of a crashed server, up to the crash. `moment` is in nanoseconds."""
    # Docker has started the server again by now, the new lines are not needed.
    query = f"stdout=1&stderr=1&timestamps=1&tail={CRASH_LINES}&until={docker_time(moment)}"
    text = without_passwords(log_text(docker("GET", f"/containers/{container}/logs?{query}", raw=True)), service)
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


class Crashes:
    """Saves the log when a server ends by itself with an error."""

    def __init__(self):
        self.since = time.time_ns()
        self.killed, self.last = set(), {}
        self.error = None

    def handle(self, event):
        self.since = event["timeNano"] + 1
        container, details = event["Actor"]["ID"], event["Actor"]["Attributes"]
        service, code = details.get("com.docker.compose.service"), details.get("exitCode")
        if service not in SERVERS.values():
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
        self.busy = {}
        self.log = deque(maxlen=20)
        self.error = None

    def request(self, data):
        """Accept one request. Everything unknown and everything about a busy server is ignored."""
        action, _, rest = data.decode("utf-8", "replace").partition(" ")
        port, *form = rest.split(" ", 1) if action == "create" else [rest]
        if action not in (*ACTIONS, "create") or port not in map(str, SERVERS) or (action == "create") != bool(form):
            return
        if form:
            try:
                form = [json.loads(form[0])]
            except ValueError:
                return
            if not isinstance(form[0], dict):
                return
            action = "start"
        port = int(port)
        with self.lock:
            if port in self.busy:
                return
            self.busy[port] = action, time.time()
        # Without the form: it may hold passwords.
        logging.info("%s %s: requested by the panel", action, SERVERS[port])
        self.queue.put((action, port, *form))

    def work(self):
        """One request after another, in a thread of its own."""
        while True:
            self.carry_out(*self.queue.get())

    def carry_out(self, action, port, form=None):
        error = None
        try:
            perform(action, port, form)
            logging.info("%s %s: done", action, SERVERS[port])
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("%s %s: %s", action, SERVERS[port], error)
        with self.lock:
            _, since = self.busy.pop(port)
            self.log.append(dict(id=time.time_ns(), time=since, end=time.time(), port=port, action=action, error=error))
        self.publish()

    def publish(self):
        with self.lock:
            try:
                found = containers()
                states = {port: found[port]["State"] if port in found else "missing" for port in SERVERS}
                self.error = None
            except DockerError as error:
                states = {}
                if self.error != str(error):
                    logging.warning("%s", error)
                self.error = str(error)
            snapshot = dict(version=1, time=time.time(), states=states, busy=self.busy, log=list(self.log),
                            settings={port: settings(port).is_file() for port in SERVERS}, forms=forms())
            temp = self.directory / "servers.tmp"
            try:
                temp.write_text(json.dumps(snapshot), encoding="utf-8")
                os.chown(temp, -1, self.gid)
                os.chmod(temp, 0o640)
                os.replace(temp, self.directory / "servers.json")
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
            threading.Thread(target=Crashes().watch, daemon=True).start()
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
                (self.directory / "servers.json").unlink(missing_ok=True)


def monitor_gid():
    """The group of the panel: MONITOR_GID in .env, as in monitor/compose.1.yml."""
    try:
        lines = (PROJECT / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    values = [line.partition("=")[2].strip().strip("\"'") for line in lines if line.startswith("MONITOR_GID=")]
    return int(values[-1]) if values and values[-1] else 1000


def run():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    signal.signal(signal.SIGTERM, lambda *args: sys.exit())
    RUN.mkdir(mode=0o755, exist_ok=True)
    Control(RUN, monitor_gid()).serve()


def install():
    crashes, owner = PROJECT / CRASHES, PROJECT.stat()
    if not crashes.exists():
        crashes.mkdir(mode=0o700)
        os.chown(crashes, owner.st_uid, owner.st_gid)
    # The leading minus: a missing directory is no error.
    folders = [crashes, *(PROJECT / FOLDER / service for service in SERVERS.values())]
    writable = " ".join(f'"-{folder}"' for folder in folders)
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
# For the logs of crashes and secret.cfg of a new server.
ReadWritePaths={writable}
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
""", encoding="utf-8")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", UNIT], check=True)
    # Also applies a new version of this file.
    subprocess.run(["systemctl", "restart", UNIT], check=True)
    print(f"Installed: {UNIT}, group {monitor_gid()}. Whoever knows the password of the panel can now stop the servers.")


def uninstall():
    subprocess.run(["systemctl", "disable", "--now", UNIT], check=False)
    UNIT_FILE.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    print(f"Uninstalled: {UNIT}. The servers stay as they are.")


def status():
    subprocess.run(["systemctl", "--no-pager", "--lines=5", "status", UNIT], check=False)
    found = containers()
    for port, service in SERVERS.items():
        print(f"{port}  {service:<18} {found[port]['Status'] if port in found else 'not created'}")


def main():
    commands = {"run": run, "install": install, "uninstall": uninstall, "status": status}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("Usage: sudo python3 control/control.py install|uninstall|status")
    if os.geteuid() != 0:
        sys.exit(f"Run as root: sudo python3 control/control.py {sys.argv[1]}")
    try:
        commands[sys.argv[1]]()
    except (DockerError, subprocess.CalledProcessError) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
