"""What the monitoring panel does with the host itself: changes its own password and restarts the machine.
Used by control.py."""
import os
from pathlib import Path
import re
import subprocess
import time

# Beside the project, mounted into the container of the panel. Stronger than the password it made itself.
FOLDER = "monitor-local"
# Sent in a header, and curl reads it between quotes in install.sh. As in host.js.
PASSWORD = re.compile(r"[!#-\[\]-~]{16,128}")
# The user in the container.
OWNER = 1000
# Ubuntu and Debian leave it after an update of the kernel or of the libraries.
REQUIRED = Path("/run/reboot-required")
# Seconds for the panel to read the answer and the journal, and for the host to go down.
NOTICE = 5
PATIENCE = 180


class HostError(Exception):
    pass


def state(stat=Path("/proc/stat")):
    """Since when the host is up, None if unknown, and whether an update waits for a reboot."""
    try:
        since = next((int(line.split()[1]) for line in stat.read_text(encoding="ascii").splitlines() if line.startswith("btime ")), None)
    except OSError:
        since = None
    return dict(since=since, required=REQUIRED.exists())


def reboot():
    """Does not return if all goes well: systemd stops this service first."""
    result = subprocess.run(["systemctl", "reboot"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=60, check=False, encoding="utf-8", errors="replace")
    if result.returncode:
        raise HostError(result.stdout.strip().splitlines()[-1] if result.stdout.strip() else f"systemctl failed: {result.returncode}")
    time.sleep(PATIENCE)
    raise HostError("The host has not gone down")


def set_password(project, value):
    """The panel reads the file again by itself."""
    if not isinstance(value, str) or not PASSWORD.fullmatch(value):
        raise HostError("The password: 16 to 128 Latin letters, digits and signs without spaces, quotes and backslashes")
    path = project / FOLDER / "password"
    temp = path.with_name("password.new")
    try:
        info = path.stat()
        owner, mode = (info.st_uid, info.st_gid), info.st_mode & 0o777
    except FileNotFoundError:
        owner, mode = (OWNER, OWNER), 0o600
    temp.unlink(missing_ok=True)
    try:
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as file:
            file.write(value + "\n")
        os.chown(temp, *owner)
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
