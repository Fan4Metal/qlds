#!/usr/bin/env python3
"""Lets the monitoring panel start, stop and restart the game servers.

The panel runs in a container without access to Docker, which would amount to root
on the host. This service runs on the host instead. It takes requests such as
"restart 27960" from a local socket, for the game servers of this project only, and
publishes their state next to the socket. "start 27962 27960" also gives the server
a copy of the secret.cfg of another one, if it has none. The panel never sees the file.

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
# The first start of a server may download the image and the maps.
COMPOSE_TIMEOUT = 3600


class DockerError(Exception):
    pass


class DockerConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def docker(method, path, body=None, timeout=60):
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


def rename(text, source, port):
    """The settings of one server for another: the mode changes in the names and leaves the tags."""
    old, new = rf"\b{MODES[source]}\b", MODES[port]

    def name(line):
        value, count = re.subn(old, new, line[2], flags=re.I)
        return line[1] + (value if count else f"{line[2]} {new}") + line[3]

    def tags(line):
        return line[1] + ",".join(t for t in line[2].split(",") if t.strip().lower() != MODES[source].lower()) + line[3]

    text = re.sub(r'^(\s*set\s+(?:sv_hostname|qlx_serverBrandTopField)\s+")([^"\n]*)(")', name, text, flags=re.M | re.I)
    return re.sub(r'^(\s*set\s+sv_tags\s+")([^"\n]*)(")', tags, text, flags=re.M | re.I)


def copy_settings(source, port):
    """Settings for a server that has none. An existing file is never changed."""
    origin, target = settings(source), settings(port)
    if target.is_file():
        return
    if not origin.is_file():
        raise DockerError(f"{FOLDER}/{SERVERS[source]}/secret.cfg is missing, there is nothing to copy")
    owner = origin.stat()
    text = rename(origin.read_bytes().decode("utf-8", "surrogateescape"), source, port)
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
    logging.info("%s/secret.cfg copied from %s", SERVERS[port], SERVERS[source])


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


def perform(action, port, source=None):
    container = containers().get(port)
    if not container:
        if action == "stop":
            return
        if source:
            copy_settings(source, port)
        compose_up(SERVERS[port])
        return
    path = f"/containers/{container['Id']}"
    if action == "stop":
        # Containers made before compose.yml got this policy have "always", with which
        # Docker would start the server at the next boot.
        docker("POST", path + "/update", {"RestartPolicy": {"Name": "unless-stopped"}})
    docker("POST", f"{path}/{action}")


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
        action, *ports = data.decode("ascii", "replace").split(" ")
        if (action not in ACTIONS or not 1 <= len(ports) <= (2 if action == "start" else 1)
                or len(set(ports)) < len(ports) or not set(ports) <= set(map(str, SERVERS))):
            return
        port, *source = map(int, ports)
        with self.lock:
            if port in self.busy:
                return
            self.busy[port] = action, time.time()
        logging.info("%s %s: requested by the panel", action, SERVERS[port])
        self.queue.put((action, port, *source))

    def work(self):
        """One request after another, in a thread of its own."""
        while True:
            self.carry_out(*self.queue.get())

    def carry_out(self, action, port, source=None):
        error = None
        try:
            perform(action, port, source)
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
                            settings={port: settings(port).is_file() for port in SERVERS})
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
            try:
                while True:
                    self.publish()
                    try:
                        self.request(control.recv(64))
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
    # The leading minus: a missing directory is no error.
    writable = " ".join(f'"-{PROJECT / FOLDER / service}"' for service in SERVERS.values())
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
# For a copy of secret.cfg.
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
