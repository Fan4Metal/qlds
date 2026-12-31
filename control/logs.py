"""What the panel and the saved crash logs show of the log of a game server: no passwords, and
none of the lines about logins that bury everything else. Used by control.py.

The game reports every login to its statistics and rcon in three lines with the password in
them. QLStats tries every public server a few times a second, those that never gave it their
password too.
"""
import ipaddress
import re

LOGIN = "zauth: "
DENIED = "zauth: - denied"
SECRET_LINE = re.compile(r"zauth|password", re.I)
MARK = "[a line with a password was here]"
# Docker puts it before every line.
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z ")
ADDRESS = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
# A shorter one would be found in ordinary words.
SHORTEST = 4
LONGEST_LINE = 1000
# In bytes, for the panel. The end matters the most.
SIZE = 400_000


def split(text):
    """The lines of a log from Docker."""
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def tidy(lines, passwords=()):
    """The lines worth reading without passwords, and how many logins were refused among them."""
    result, denied = [], 0
    passwords = sorted((value for value in passwords if value and len(value) >= SHORTEST), key=len, reverse=True)
    for line in lines:
        if LOGIN in line:
            denied += DENIED in line
            continue
        if SECRET_LINE.search(line):
            stamp = STAMP.match(line)
            line = (stamp[0] if stamp else "") + MARK
        for value in passwords:
            line = line.replace(value, "***")
        result.append(line)
    return result, denied


def hide(match):
    try:
        return "x.x.x.x" if ipaddress.ip_address(match[0]).is_global else match[0]
    except ValueError:
        return match[0]


def shown(lines):
    """The text for the panel: without addresses and control characters, not too long."""
    text = "\n".join("".join(char for char in ADDRESS.sub(hide, line[:LONGEST_LINE]) if char == "\t" or char.isprintable()) for line in lines)
    data = text.encode("utf-8", "replace")
    if len(data) > SIZE:
        # From the beginning of a line.
        text = data[-SIZE:].decode("utf-8", "ignore").partition("\n")[2]
    return text
