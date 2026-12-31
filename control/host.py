"""What the monitoring panel changes on the host itself: its own password. Used by control.py."""
import os
import re

# Beside the project, mounted into the container of the panel. Stronger than the password it made itself.
FOLDER = "monitor-local"
# Sent in a header, and curl reads it between quotes in install.sh. As in host.js.
PASSWORD = re.compile(r"[!#-\[\]-~]{16,128}")
# The user in the container.
OWNER = 1000


class HostError(Exception):
    pass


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
