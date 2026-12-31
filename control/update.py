#!/usr/bin/env python3
"""New versions of the project and backups for the monitoring panel. Used by control.py.

Once a day the service asks Git whether there is a new version, UPDATE_CHECK=0 in .env stops
that. The button in the panel starts the update as a systemd unit of its own, qlds-update,
because the control service and the panel restart in the middle of it:

    a backup -> git merge --ff-only -> the new panel is built and started -> it has to answer

If any step fails, the previous version comes back. An update that was cut off, by a reboot for
example, is undone by the control service. The game servers go on all the time.

    journalctl -u qlds-update     # how it went
"""
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import backup
from backup import git
from geoblock import outside

UNIT = "qlds-update"
# In the folder of the backups: outlives a reboot.
STATUS = "update.json"
DAY = 86400
# After a failure the next try of the daily check comes sooner.
RETRY = 6 * 3600
# How long after its start the service first asks, and how often it looks at the folder itself.
FIRST = 60
LOOK = 30
# As many changes are listed.
CHANGES = 30
# Room for the new image of the panel, and for that of the game: 2.3 GB, unpacked while it is loaded.
DISK = 1 << 30
GAME_DISK = 6 << 30
WAIT = 90
# The panel refuses a request without its password, but it answers.
PROBE = ('import http.client as h; c = h.HTTPConnection("127.0.0.1", 8787, timeout=5); c.request("GET", "/"); '
         'raise SystemExit(c.getresponse().status not in (200, 401))')


class UpdateError(Exception):
    pass


def text_of(project, *arguments):
    return git(project, *arguments).decode("utf-8", "replace").strip()


def names_of(project, *arguments):
    return set(filter(None, git(project, *arguments, "-z").decode("utf-8", "replace").split("\0")))


def as_owner(project, *arguments):
    """Git commands that write: as the owner of the project, or the owner could not use it any more."""
    outside(["env", "GIT_TERMINAL_PROMPT=0", "GIT_SSH_COMMAND=ssh -oBatchMode=yes", "git", "-C", str(project), *arguments],
            timeout=300, uid=project.stat().st_uid)


def obstacle(project):
    """Why the new version cannot be put in place, None if it can."""
    if text_of(project, "rev-list", "--count", "@{u}..HEAD") != "0":
        return "The project has commits of its own here, update it by hand"
    here = names_of(project, "diff", "--name-only", "HEAD") | names_of(project, "ls-files", "--others")
    both = sorted(here & names_of(project, "diff", "--name-only", "HEAD", "@{u}"))
    if both:
        return f"Changed both here and in the new version: {', '.join(both[:5])}{' ...' if len(both) > 5 else ''}"
    return None


def version(project, name):
    commit, _, moment = text_of(project, "log", "-1", "--format=%H %ct", name).partition(" ")
    return dict(commit=commit, time=int(moment)) if moment else None


def look(project):
    """The version that is there and the one that could be, as of the last check."""
    present, upstream = version(project, "HEAD"), version(project, "@{u}")
    result = dict(present=present, available=bool(present and upstream), checked=None, count=0, changes=[], obstacle=None)
    if not result["available"]:
        return result
    try:
        # Git leaves it empty after a failure.
        stat = (project / ".git/FETCH_HEAD").stat()
        result["checked"] = stat.st_mtime if stat.st_size else None
    except OSError:
        pass
    result["count"] = int(text_of(project, "rev-list", "--count", "HEAD..@{u}") or 0)
    if result["count"]:
        result.update(changes=text_of(project, "log", f"-{CHANGES}", "--format=%s", "HEAD..@{u}").splitlines(),
                      latest=upstream, obstacle=obstacle(project))
    return result


def read_status(project):
    try:
        data = json.loads((project / backup.FOLDER / STATUS).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(project, **changes):
    """`step` is there while the update goes on."""
    path = project / backup.FOLDER / STATUS
    data = {**read_status(project), **changes}
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temp, path)
    if changes.get("step"):
        logging.info("Step: %s", changes["step"])


def unit_runs():
    result = subprocess.run(["systemctl", "is-active", UNIT + ".service"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=10, check=False, encoding="utf-8")
    return result.stdout.strip() in ("active", "activating", "deactivating")


def start_unit(project, command):
    result = subprocess.run(["systemd-run", "--quiet", "--collect", f"--unit={UNIT}", f"--working-directory={project}",
                             sys.executable, "-B", str(project / "control/update.py"), command],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, check=False, encoding="utf-8", errors="replace")
    if result.returncode:
        raise UpdateError(result.stdout.strip()[-200:] or "systemd-run failed")


class Upkeep:
    """The state for the panel and its requests: {"check": true}, {"backup": true}, {"update": true}."""

    def __init__(self, project, gid, automatic, occupied, finished):
        """`automatic` tells whether to check by itself, `occupied` what the service is busy with,
        `finished` gets the name of an action for the journal, its beginning and the error."""
        self.project, self.gid = project, gid
        self.automatic, self.occupied, self.finished = automatic, occupied, finished
        self.lock = threading.Lock()
        self.seen, self.looked = None, 0
        self.tried = time.monotonic() - RETRY + FIRST
        # The error of the last check, the work in progress and the answer to the last request.
        self.error = self.busy = self.answer = None
        # An update that this process has seen going on.
        self.watched = False
        self.idle = 0

    def updating(self):
        return bool(read_status(self.project).get("step"))

    def state(self):
        now, status = time.monotonic(), read_status(self.project)
        self.follow(status)
        if not self.seen or now - self.looked >= LOOK:
            self.seen, self.looked = look(self.project), now
        if (self.seen["available"] and not self.busy and not status.get("step") and now - self.tried >= RETRY
                and time.time() - (self.seen["checked"] or 0) >= DAY and self.automatic()):
            self.begin("check", None)
        busy = dict(action="update", step=status["step"], time=status["time"]) if status.get("step") else self.busy
        last = {key: status.get(key) for key in ("time", "end", "before", "after", "error", "back")} if status.get("end") else None
        return dict(self.seen, error=self.error, automatic=self.automatic(), busy=busy, answer=self.answer, last=last,
                    backups=backup.saved(self.project))

    def follow(self, status):
        """Write the end of an update to the journal, and undo one that was cut off."""
        if status.get("step"):
            self.watched = True
            # The unit may be only starting.
            self.idle = 0 if unit_runs() else self.idle + 1
            if self.idle < 5:
                return
            self.idle = 0
            if status.get("recovery"):
                write_status(self.project, step=None, end=time.time(), back=False, error=f"The update was interrupted, see journalctl -u {UNIT}")
                return
            logging.warning("The update was interrupted, the previous version comes back")
            write_status(self.project, recovery=True)
            try:
                start_unit(self.project, "recover")
            except (UpdateError, OSError, subprocess.SubprocessError) as error:
                logging.error("Cannot start %s: %s", UNIT, error)
        elif self.watched and status.get("end"):
            self.watched, self.seen = False, None
            self.finished("update", status["time"], status.get("error"))

    def request(self, form):
        name = form.pop("request", None)
        name = name if isinstance(name, str) else None
        action = next((action for action in ("check", "backup", "update") if form == {action: True}), None)
        if action:
            self.begin(action, name)

    def begin(self, action, name):
        with self.lock:
            if self.busy or self.updating():
                self.answer = dict(request=name, error="The previous task is not over yet")
                return
            self.busy = dict(action=action, step=None, time=time.time())
        threading.Thread(target=self.carry_out, args=(action, name), daemon=True).start()

    def carry_out(self, action, name):
        since, error = time.time(), None
        try:
            {"check": self.check, "backup": lambda: backup.create(self.project, self.gid), "update": self.update}[action]()
        except Exception as failure:
            error = str(failure)[:300] or type(failure).__name__
            logging.error("%s: %s", action, error)
        if action == "check":
            self.error, self.tried = error, time.monotonic()
        with self.lock:
            self.seen = self.busy = None
            # The daily check has not been asked for.
            if name:
                self.answer = dict(request=name, error=error)
        if action == "backup" or action == "update" and error:
            self.finished(action, since, error)

    def check(self):
        if not look(self.project)["available"]:
            raise UpdateError("The folder of the project does not follow a branch in Git")
        as_owner(self.project, "fetch", "--quiet")

    def update(self):
        work = self.occupied()
        if work:
            raise UpdateError(f"The service is busy: {work}. Try again when it is done")
        reason = obstacle(self.project)
        if reason:
            raise UpdateError(reason)
        backup.folder(self.project, self.gid)
        path = self.project / backup.FOLDER / STATUS
        path.unlink(missing_ok=True)
        write_status(self.project, step="backup", time=time.time())
        try:
            start_unit(self.project, "run")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.watched = True


def wait_for(what, check):
    end = time.monotonic() + WAIT
    while not check():
        if time.monotonic() > end:
            raise UpdateError(f"{what} did not start in {WAIT} seconds")
        time.sleep(2)


def panel_answers():
    import control
    try:
        control.compose("exec", "-T", "monitor", "python3", "-c", PROBE)
        return True
    except control.DockerError:
        return False


def start(project):
    """Put the control service and the panel that are in the folder now to work."""
    import control
    write_status(project, step="control")
    since = time.time()
    subprocess.run([sys.executable, "-B", str(project / "control/control.py"), "install"], check=True, timeout=300)
    wait_for("The control service", lambda: control.saved_at(control.RUN / "servers.json") > since)
    write_status(project, step="panel")
    control.compose("up", "-d", "--no-deps", "monitor")
    wait_for("The panel", panel_answers)
    # It could have been the last moment before a crash.
    time.sleep(5)
    if not panel_answers():
        raise UpdateError("The panel stopped right after its start")


def apply(project):
    """The part of an update that the new version does itself."""
    import control
    if not control.has_image():
        write_status(project, step="image")
        free = shutil.disk_usage(project).free
        if free < GAME_DISK:
            raise UpdateError(f"The new image of the game needs {GAME_DISK >> 30} GB on the disk, {free >> 20} MB are free")
        with control.filter_paused():
            backup.docker("pull", control.image(), timeout=control.COMPOSE_TIMEOUT)
    write_status(project, step="build")
    with control.filter_paused():
        control.compose("build", "monitor")
    start(project)


def keep_image(project):
    """Give the present image of the panel a second name, the update takes the first one away."""
    panel = backup.container(project, "monitor")
    if not panel:
        raise UpdateError("The panel has no container")
    image, name = backup.docker("inspect", "--format", "{{.Image}} {{.Config.Image}}", panel[0]).decode().split()
    previous = name.partition(":")[0] + ":previous"
    try:
        old = backup.docker("image", "inspect", "--format", "{{.Id}}", previous).decode().strip()
    except backup.BackupError:
        old = None
    backup.docker("tag", image, previous)
    if old and old != image:
        try:
            backup.docker("image", "rm", old)
        except backup.BackupError as error:
            logging.info("The image before the previous one stays: %s", error)
    write_status(project, image=[previous, name])


def go_back(project, status):
    """The previous version, as it was before the update."""
    write_status(project, step="back")
    if text_of(project, "rev-parse", "HEAD") != status["before"]:
        # Keeps what the owner has edited.
        as_owner(project, "reset", "--quiet", "--keep", status["before"])
    if status.get("image"):
        backup.docker("tag", *status["image"])
    start(project)


def undo(project, error):
    """Bring the previous version back, if there is anything to undo, and tell how it ended."""
    status, back = read_status(project), None
    if status.get("before") and (status.get("after") or text_of(project, "rev-parse", "HEAD") != status["before"]):
        try:
            go_back(project, status)
            back = True
        except Exception as failure:
            logging.exception("The previous version is not back")
            back, error = False, f"{error}. The previous version is not back either: {failure}"
    write_status(project, step=None, end=time.time(), error=error[:300], back=back)


def run(project):
    import control
    try:
        write_status(project, step="backup", before=text_of(project, "rev-parse", "HEAD"))
        free = shutil.disk_usage(project).free
        if free < DISK:
            raise UpdateError(f"Not enough room on the disk: {free >> 20} MB free, {DISK >> 20} MB needed")
        backup.create(project, control.monitor_gid())
        write_status(project, step="fetch")
        as_owner(project, "fetch", "--quiet")
        latest = text_of(project, "rev-parse", "@{u}")
        if latest == read_status(project)["before"]:
            raise UpdateError("There is no new version")
        reason = obstacle(project)
        if reason:
            raise UpdateError(reason)
        # From here on there is something to undo.
        keep_image(project)
        as_owner(project, "merge", "--quiet", "--ff-only", "--no-overwrite-ignore", latest)
        write_status(project, after=latest)
        # The new version may have other steps than this one.
        result = subprocess.run([sys.executable, "-B", str(project / "control/update.py"), "apply"], stdin=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=2 * control.COMPOSE_TIMEOUT, check=False, encoding="utf-8", errors="replace")
        sys.stderr.write(result.stderr)
        if result.returncode:
            lines = [line for line in result.stderr.splitlines() if line.strip()]
            raise UpdateError(lines[-1].replace("ERROR: ", "", 1) if lines else f"The new version failed with code {result.returncode}")
        write_status(project, step=None, end=time.time(), error=None, back=None)
    except Exception as failure:
        logging.exception("The update failed")
        undo(project, str(failure) or type(failure).__name__)
        sys.exit(1)


def main():
    import control
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    commands = {"run": lambda: run(control.PROJECT), "apply": lambda: apply(control.PROJECT),
                "recover": lambda: undo(control.PROJECT, "The update was interrupted")}
    if len(sys.argv) != 2 or sys.argv[1] not in commands or os.geteuid() != 0:
        sys.exit("Started by the control service. By hand: sudo bash install.sh --update")
    try:
        commands[sys.argv[1]]()
    except (UpdateError, backup.BackupError, control.DockerError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
