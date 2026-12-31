"""The whitelist of the XDP filter for the monitoring panel. Used by control.py.

The filter lets the panel change its thresholds, but not the whitelist: these addresses skip every
check. So it is this service, not the filter, that writes the list into the config of the filter,
which reads the file again within a second.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess

from geoblock import outside

CONFIG = Path("/etc/xdp-rate-limit/config.json")
# What the filter does without this key.
DEFAULT = ["127.0.0.1"]
# A larger network is a hole in the protection, it is added by hand only.
WIDEST = 16
MOST = 200
PANEL = "8787"
# How sshd names the process of somebody who has logged in: "sshd: user@pts/0", or "sshd: user" with
# only a tunnel. Before that it is "sshd: user [net]", half of the Internet tries passwords there.
LOGGED_IN = re.compile(r"sshd(?:-session)?: [^\s\[\]]+")


class WhitelistError(Exception):
    pass


def network(entry):
    """None for what the filter skips."""
    try:
        return ipaddress.IPv4Network(entry, strict=False)
    except ValueError:
        return None


def read():
    try:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        entries = config.get("whitelist", DEFAULT)
        if isinstance(entries, list) and all(isinstance(entry, str) for entry in entries):
            return config, entries
    except (OSError, ValueError, AttributeError) as error:
        raise WhitelistError(f"Cannot read {CONFIG}: {type(error).__name__}") from None
    raise WhitelistError(f"Wrong whitelist in {CONFIG}")


def title(pid):
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def sessions():
    """(process, local end, remote end, milliseconds without data from there) of the connections of
    those who are logged in over SSH now."""
    try:
        lines = subprocess.run(["ss", "-HtnpiO", "state", "established"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=10, check=False, encoding="utf-8", errors="replace").stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in lines:
        parts = line.split(None, 4)
        if len(parts) == 5 and '"sshd' in parts[4]:
            ends = [(address.strip("[]").rpartition("::ffff:")[2], port) for address, _, port in (end.rpartition(":") for end in parts[2:4])]
            silent = re.search(r"\blastrcv:(\d+)", parts[4])
            found += [(pid, *ends, int(silent[1]) if silent else 0) for pid in re.findall(r"pid=(\d+)", parts[4]) if LOGGED_IN.fullmatch(title(pid))]
    return found


def outer(address):
    """Whether it is not this very host: sshd connects to it for the tunnels."""
    return not address.startswith("127.") and address != "::1"


def ssh_clients():
    """IPv4 addresses of those who are logged in over SSH now."""
    return sorted({address for _, _, (address, _), _ in sessions() if network(address) and outer(address)})


def tunnel():
    """SSH_CONNECTION of the session through which the panel is open, or else of any other. None without one.
    A connection that broke long ago may still be there, so the latest one to say something is taken."""
    found = sessions()
    panel = {pid for pid, _, there, _ in found if there == ("127.0.0.1", PANEL)}
    chosen = sorted((pid not in panel, silent, *there, *here) for pid, here, there, silent in found if outer(there[0]))
    return " ".join(chosen[0][2:]) if chosen else None


def listing():
    """The entries, and {address with SSH: entries that cover it}."""
    entries = read()[1]
    return dict(entries=entries, ssh={address: [entry for entry in entries if network(entry) and network(address).subnet_of(network(entry))]
                                      for address in ssh_clients()})


def save(folder, config):
    """Whole and at once, with the same owner and mode: the filter may read it at any moment."""
    temp, target = folder / "filter.new", CONFIG.resolve()
    info, new = target.stat(), f"{target}.new"
    temp.unlink(missing_ok=True)
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump(config, file, indent=2)
        file.write("\n")
    try:
        outside(["install", "-m", f"{info.st_mode & 0o777:o}", "-o", str(info.st_uid), "-g", str(info.st_gid), str(temp), new], timeout=30)
        outside(["mv", "-f", new, str(target)], timeout=30)
    finally:
        temp.unlink(missing_ok=True)


def change(folder, form):
    """Add or remove one address or network. Returns whether that changed the list."""
    config, entries = read()
    action, entry = form.get("do"), form.get("address")
    if action == "list":
        return False
    if action not in ("add", "remove") or not isinstance(entry, str):
        raise WhitelistError("Unknown request")
    if action == "remove":
        if entry not in entries:
            raise WhitelistError("There is no such entry any more")
        new = [other for other in entries if other != entry]
    else:
        wanted = network(entry.strip())
        if not wanted:
            raise WhitelistError("Not an IPv4 address or network")
        if wanted.prefixlen < WIDEST:
            raise WhitelistError(f"The network is too large, /{WIDEST} at most")
        covering = next((other for other in entries if network(other) and wanted.subnet_of(network(other))), None)
        if covering:
            raise WhitelistError(f"Already in the list: {covering}")
        if len(entries) >= MOST:
            raise WhitelistError("The list is full")
        new = [*entries, str(wanted.network_address) if wanted.prefixlen == 32 else str(wanted)]
    save(folder, {**config, "whitelist": new})
    return True
