"""Installs the XDP filter for the monitoring panel, if it was left out at first. Used by control.py.

install.sh --add-filter does the work, the same as during the installation of the whole. A driver may
drop the connection when the filter comes, so the script looks whether the one of the administrator
still works, and takes the filter off again if it does not. The panel is open through an SSH tunnel,
that is the connection to look at.
"""
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time

from geoblock import outside
import whitelist

# The installer handles only this copy of the project.
FOLDER = Path("/opt/qlds")
UNIT_FILE = Path("/etc/systemd/system/xdp-rate-limit@.service")
# How often to look at the units, and how long all may take: a compiler is downloaded.
CHECK = 10
TIMEOUT = 1800
# Room for the compiler, if there is none.
DISK = 3 << 29


def works():
    """Whether a filter runs on any interface, None if that is unknown."""
    try:
        result = subprocess.run(["systemctl", "list-units", "--plain", "--no-legend", "xdp-rate-limit@*"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False, encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    # The unit, whether its file is loaded, whether it is active.
    return any(line.split()[2] in ("active", "activating", "reloading") for line in result.stdout.splitlines() if len(line.split()) > 2)


class Shield:
    """The state for the panel and its request: {"install": true}."""

    def __init__(self, project, occupied, enough_memory, finished):
        """`occupied` tells what the service is busy with, `enough_memory` raises an error if there is
        too little, `finished` gets the name of the action for the journal, its beginning and the error."""
        self.project, self.occupied, self.enough_memory, self.finished = project, occupied, enough_memory, finished
        self.lock = threading.Lock()
        self.checked, self.on = 0, None
        # The work in progress: {time}. What became of the last request: {time, error}.
        self.busy = self.answer = None

    def state(self):
        if not self.checked or time.monotonic() - self.checked >= CHECK:
            self.on, self.checked = works(), time.monotonic()
        return dict(on=self.on, stopped=not self.on and UNIT_FILE.is_file(), able=self.project == FOLDER, busy=self.busy, answer=self.answer)

    def request(self, form):
        if form != {"install": True}:
            return
        # Before the work begins, it counts itself.
        work = self.occupied()
        with self.lock:
            if self.busy:
                return
            self.busy = dict(time=time.time())
        threading.Thread(target=self.carry_out, args=(work,), daemon=True).start()

    def carry_out(self, work):
        since, error = time.time(), None
        try:
            if work:
                # The filter would take a download for an attack.
                raise RuntimeError(f"The service is busy: {work}. Try again when it is done")
            self.install()
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("filter: %s", error)
        self.on, self.checked = works(), time.monotonic()
        with self.lock:
            self.busy, self.answer = None, dict(time=time.time(), error=error)
        self.finished("filter-install", since, error)

    def install(self):
        if self.project != FOLDER:
            raise RuntimeError("The project was installed by hand, install the filter as monitor/README.md says")
        if works() is not False:
            raise RuntimeError("The filter works already")
        self.enough_memory("the filter")
        free = shutil.disk_usage(self.project).free
        if not shutil.which("clang") and free < DISK:
            raise RuntimeError(f"Not enough room on the disk: {free >> 20} MB free, {DISK >> 20} MB needed")
        session = whitelist.tunnel()
        outside(["env", *([f"SSH_CONNECTION={session}"] if session else []), "nice", "bash", str(self.project / "install.sh"), "--add-filter"], timeout=TIMEOUT)
