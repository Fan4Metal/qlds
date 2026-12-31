"""The geo-block of the game ports for the monitoring panel: on or off, the open countries,
the exceptions. geoblock/geoblock.sh does the work, this file writes down what was chosen
and tells how it really is. Used by control.py.

The choice goes into the git-ignored geoblock/panel.conf, so geoblock.conf stays as it is in
the project. The exceptions are geoblock/allow.txt, the same file that is edited by hand.
"""
from contextlib import nullcontext
import ipaddress
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

UNIT_FILE = Path("/etc/systemd/system/qlds-geoblock.service")
# The lists of networks, v4/ru.zone.
CACHE = Path("/var/lib/qlds-geoblock")
CHAIN = "QLDS-GEO"
PACKAGES = ("ipset", "iptables", "curl")
CODE = re.compile("[a-z]{2}")
COUNTRIES = 260
# The exceptions come in one request with the countries. A longer file is edited by hand only.
ALLOW_SIZE = 4500
# The widest network of an exception, by the version of IP.
WIDEST = {4: 8, 6: 16}
# How often to look at the rules, and how long all the lists may take.
CHECK = 10
TIMEOUT = 3600


def outside(command, timeout=TIMEOUT, uid=0):
    """Run a command as root, or another user, outside the sandbox of the control service, which may not write to
    the system. The last error it printed becomes an exception."""
    result = subprocess.run(["systemd-run", "--quiet", "--wait", "--collect", "--pipe", f"--property=RuntimeMaxSec={timeout}", f"--uid={uid}",
                             "--setenv=DEBIAN_FRONTEND=noninteractive", "--setenv=NEEDRESTART_MODE=l", *command],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout + 60,
                            check=False, encoding="utf-8", errors="replace")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if result.returncode:
        errors = [line for line in lines if line.startswith(("ERROR:", "E:"))] or lines
        raise RuntimeError(errors[-1].partition(": ")[2] or errors[-1] if errors else f"{command[0]} failed: {result.returncode}")
    for line in lines:
        logging.info("%s", line)


def rules_work(folder):
    """Whether the rules are in the firewall right now, None if that is unknown."""
    if not shutil.which("iptables"):
        return False
    try:
        # The older iptables wants a lock file, and /run is read-only here.
        result = subprocess.run(["iptables", "-S"], env={**os.environ, "XTABLES_LOCKFILE": str(folder / "xtables.lock")},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False, encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    lines = result.stdout.splitlines()
    return f"-A DOCKER-USER -j {CHAIN}" in lines and any(line.startswith(f"-A {CHAIN} ") and line.endswith("-j DROP") for line in lines)


def read_rules(path):
    """The countries and whether refused addresses are sampled, None for what the file does not set."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    # Never executed here, only by the script.
    countries = re.search(r'^GEOBLOCK_COUNTRIES="([a-zA-Z\s]+)"', text, re.M)
    sample = re.search(r"""^GEOBLOCK_SAMPLE=["']?([01])\b""", text, re.M)
    return sorted(set(countries[1].lower().split())) if countries else None, sample[1] == "1" if sample else None


def check_allow(text):
    if len(text.encode()) > ALLOW_SIZE:
        raise ValueError("The list of exceptions is too long")
    if any(not char.isprintable() and char not in "\n\t" for char in text):
        raise ValueError("The list of exceptions has wrong characters")
    for line in text.split("\n"):
        entry = "".join(line.partition("#")[0].split())
        if not entry:
            continue
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            raise ValueError(f"Not an address: {entry[:60]}") from None
        if network.prefixlen < WIDEST[network.version]:
            raise ValueError(f"The network is too large: {entry}")


class Geoblock:
    def __init__(self, project, folder, gid, paused):
        """`folder` is a place to write to, `paused` keeps the filter from banning during a download."""
        self.files, self.folder, self.gid, self.paused = project / "geoblock", folder, gid, paused
        self.lock = threading.Lock()
        self.checked, self.on = 0, None
        # The work in progress: {time, on, refresh}. What became of the last request: {request, error}.
        self.busy = self.answer = None

    def look(self):
        """The real state of the rules."""
        self.on, self.checked = rules_work(self.folder), time.monotonic()
        return self.on

    def choice(self):
        """The countries and the sampling in force, and the same of the project."""
        default = read_rules(self.files / "geoblock.conf")
        default = default[0] or [], bool(default[1])
        chosen = read_rules(self.files / "panel.conf")
        return tuple(ours if own is None else own for own, ours in zip(chosen, default)), default

    def allow(self):
        try:
            return (self.files / "allow.txt").read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def state(self):
        """For the panel."""
        if not (self.files / "geoblock.conf").is_file():
            return None
        busy = self.busy
        if not busy and (not self.checked or time.monotonic() - self.checked >= CHECK):
            self.look()
        (countries, sample), (default, _) = self.choice()
        allow = self.allow()
        lists = [self.dates(family, countries) for family in ("v4", "v6")]
        if busy:
            since = busy["time"] if busy["refresh"] else 0
            ready = [sum(date >= since for date in dates.values()) for dates in lists]
            # IPv6 comes second, if the host has it at all.
            busy = dict(busy, ready=ready[1] if ready[0] == len(countries) and ready[1] else ready[0], total=len(countries))
        return dict(on=self.on, countries=countries, default=default, sample=sample, busy=busy, answer=self.answer,
                    allow=allow if len(allow.encode()) <= ALLOW_SIZE else None,
                    missing=[code for code in countries if code not in lists[0]], updated=min(lists[0].values(), default=None))

    @staticmethod
    def dates(family, countries):
        """{country: when its list was downloaded}."""
        result = {}
        for code in countries:
            try:
                result[code] = (CACHE / family / f"{code}.zone").stat().st_mtime
            except OSError:
                pass
        return result

    def request(self, form, finished):
        """Carry out a request in a thread of its own: the lists take minutes. `finished` gets the
        name of the action for the journal, its beginning and the error."""
        name = form.pop("request", None)
        name = name if isinstance(name, str) else None
        refresh = form == {"refresh": True}
        with self.lock:
            if self.busy:
                self.answer = dict(request=name, error="The previous change is not over yet")
                return
            self.busy = dict(time=time.time(), on=refresh or form.get("on") is True, refresh=refresh)
        threading.Thread(target=self.carry_out, args=(name, None if refresh else form, finished), daemon=True).start()

    def carry_out(self, name, form, finished):
        since, error, before = time.time(), None, self.look()
        action = "geo-lists" if form is None else "geo-change" if form.get("on") == bool(before) else "geo-on" if form.get("on") else "geo-off"
        try:
            if form is None:
                self.refresh(before)
            else:
                self.change(form, before)
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("%s: %s", action, error)
        self.look()
        with self.lock:
            self.busy, self.answer = None, dict(request=name, error=error)
        finished(action, since, error)

    def script(self, action, download=True):
        with self.paused() if download else nullcontext():
            outside(["/bin/bash", str(self.files / "geoblock.sh"), action])

    def refresh(self, before):
        if not before:
            raise ValueError("The geo-block is off")
        since, ((countries, _), _) = time.time() - 1, self.choice()
        self.script("update")
        dates = self.dates("v4", countries)
        # The script goes on with the lists it has.
        old = [code for code in countries if dates.get(code, 0) < since]
        if old:
            raise RuntimeError(f"{len(old)} of {len(countries)} lists were not downloaded")

    def change(self, form, before):
        if form.keys() - {"allow"} != {"on", "countries", "sample"} or not all(isinstance(form[key], bool) for key in ("on", "sample")):
            raise ValueError("Not a form of the geo-block")
        if not isinstance(form["countries"], str) or not isinstance(form.get("allow", ""), str):
            raise ValueError("Not a form of the geo-block")
        countries = sorted(set(form["countries"].split()))
        if not 0 < len(countries) <= COUNTRIES or not all(map(CODE.fullmatch, countries)):
            raise ValueError("Wrong list of countries")
        if UNIT_FILE.is_file() and f'"{self.files}/' not in UNIT_FILE.read_text(encoding="utf-8"):
            raise ValueError(f"The geo-block belongs to another copy of the project, see {UNIT_FILE}")
        new = {}
        if "allow" in form and form["allow"] != self.allow():
            check_allow(form["allow"])
            new["allow.txt"] = form["allow"].rstrip() + "\n" if form["allow"].strip() else None
        _, default = self.choice()
        # As in the project: follow it further.
        new["panel.conf"] = None if (countries, form["sample"]) == default else (
            "# The choice made in the monitoring panel, stronger than geoblock.conf. Written by\n"
            "# control/geoblock.py. Delete this file to go back to geoblock.conf.\n"
            f'GEOBLOCK_COUNTRIES="{" ".join(countries)}"\n'
            f"GEOBLOCK_SAMPLE={int(form['sample'])}\nGEOBLOCK_SAMPLE_GID={self.gid}\n")
        old = {name: path.read_text(encoding="utf-8") if path.is_file() else None for name in new for path in [self.files / name]}
        self.write(new)
        try:
            if form["on"]:
                self.turn_on(countries)
            elif before is not False or UNIT_FILE.is_file():
                self.script("uninstall", download=False)
        except Exception:
            # The files tell what is in force.
            self.write(old)
            if form["on"]:
                try:
                    self.script("install" if before else "uninstall", download=False)
                except Exception as failure:
                    logging.error("The previous state of the geo-block is not back: %s", failure)
            raise

    def turn_on(self, countries):
        absent = not all(map(shutil.which, PACKAGES))
        download = absent or any(len(self.dates(family, countries)) < len(countries) for family in ("v4", "v6"))
        with self.paused() if download else nullcontext():
            if absent and shutil.which("apt-get"):
                install = f"apt-get -o DPkg::Lock::Timeout=600 install -y {' '.join(PACKAGES)}"
                outside(["/bin/sh", "-c", f"{install} || {{ apt-get update && {install}; }}"])
            # Sets up the units too, which the sampling needs.
            self.script("install", download=False)

    def write(self, files):
        owner = (self.files / "geoblock.conf").stat()
        for name, text in files.items():
            path = self.files / name
            if text is None:
                path.unlink(missing_ok=True)
                continue
            temp = path.with_name(name + ".tmp")
            temp.write_bytes(text.encode())
            os.chown(temp, owner.st_uid, owner.st_gid)
            os.chmod(temp, 0o644)
            os.replace(temp, path)
