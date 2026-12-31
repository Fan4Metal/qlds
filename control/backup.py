#!/usr/bin/env python3
"""One file with everything this host has of its own: the settings of the servers, permissions and
bans, the history of the panel. The panel makes and downloads it, it comes back on the host only:

    sudo python3 control/backup.py create
    sudo python3 control/backup.py restore FILE [--yes]

The file holds passwords, the token of the Telegram bot and data of the players. Maps, the image of
the game and the database of cities are not in it, they are downloaded again.
"""
from contextlib import suppress
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import time

FOLDER = "backups"
NAME = re.compile(r"qlds-[0-9]{8}-[0-9]{6}\.tar\.gz")
KEEP = 5
VERSION = 1
FILTER = Path("/etc/xdp-rate-limit/config.json")
# A file of the owner in the project larger than this is no setting.
LARGEST = 10 << 20
# Known to Git as not its own, but wanted here.
OWN = (".env", "access.txt", "geoblock/allow.txt", "geoblock/panel.conf", "servers/*/secret.cfg", "monitor-local/*", "instances/**/*")
# Run in the image of the panel: only it may write to the databases, and SQLite copies them whole.
SAVE = """
import sqlite3, sys, tarfile
from pathlib import Path
data, temp = Path("/data"), Path("/data/.backup.db")
temp.unlink(missing_ok=True)
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
    for path in sorted(data.iterdir()):
        if not path.is_file() or path.name.startswith((".", "city-")) or path.suffix not in (".db", ".json", ""):
            continue
        if path.suffix == ".db":
            source, copy = sqlite3.connect(path), sqlite3.connect(temp)
            with copy:
                source.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
            source.close(), copy.close()
            archive.add(temp, path.name)
            temp.unlink()
        else:
            archive.add(path, path.name)
"""
LOAD = """
import re, shutil, sys, tarfile
from pathlib import Path
data = Path("/data")
for path in data.glob("*.db*"):
    path.unlink()
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
    for member in archive:
        if member.isfile() and re.fullmatch("[a-z]+([.](db|json))?", member.name):
            with open(data / member.name, "wb") as file:
                shutil.copyfileobj(archive.extractfile(member), file)
            (data / member.name).chmod(0o600 if member.name in ("password", "telegram.json") else 0o644)
"""


class BackupError(Exception):
    pass


def docker(*arguments, data=None, timeout=600):
    result = subprocess.run(["docker", *arguments], input=data, stdin=None if data is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
    if result.returncode:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        raise BackupError(lines[-1] if lines else f"docker {arguments[0]} failed")
    return result.stdout


def container(project, service):
    """The id and the state of a container of the project, None without one."""
    found = docker("ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.State}}", "--filter", f"label=com.docker.compose.project.working_dir={project}",
                   "--filter", f"label=com.docker.compose.service={service}", "--filter", "label=com.docker.compose.oneoff=False").decode().split("\n")[0]
    return found.split(" ") if found else None


def in_panel(panel, script, data=None):
    """Run a script next to the panel, whether it works or not, with its volumes and its user."""
    image = docker("inspect", "--format", "{{.Image}}", panel).decode().strip()
    return docker("run", "--rm", "-i", "--network", "none", "--volumes-from", panel, "--user", "1000:1000", "--entrypoint", "python3",
                  image, "-c", script, data=data if data is not None else b"")


def git(project, *arguments):
    """What Git answers, nothing if it cannot. Only for reading: the files in .git belong to the owner of the project."""
    try:
        result = subprocess.run(["git", "-c", f"safe.directory={project}", "-C", str(project), *arguments], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, check=False, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return result.stdout if result.returncode == 0 else b""


def project_files(project):
    """The files that an update of the project does not bring."""
    names = {path.relative_to(project).as_posix() for pattern in OWN for path in project.glob(pattern) if path.is_file()}
    # Plugins and configs that the owner has added.
    names.update(git(project, "ls-files", "--others", "--exclude-standard", "-z").decode(errors="surrogateescape").split("\0"))
    for name in sorted(filter(None, names)):
        path = project / name
        if (path.is_file() and not path.is_symlink() and path.stat().st_size <= LARGEST and not name.endswith((".mmdb", ".tmp"))
                and not name.startswith((FOLDER + "/", "local/"))):
            yield name, path


def saved(project):
    """The backups that are there, the latest first."""
    paths = sorted((path for path in (project / FOLDER).glob("qlds-*.tar.gz") if NAME.fullmatch(path.name)), key=lambda path: path.name, reverse=True)
    result = []
    for path in paths:
        with suppress(OSError):
            result.append(dict(name=path.name, size=path.stat().st_size, time=path.stat().st_mtime))
    return result


def folder(project, gid):
    """Where the backups are: open to the panel for reading, closed to others."""
    path = project / FOLDER
    path.mkdir(mode=0o750, exist_ok=True)
    os.chown(path, project.stat().st_uid, gid)
    os.chmod(path, 0o750)
    return path


def create(project, gid, needed=None):
    """Make a backup, return its name. Only the last ones stay, and the one that is needed."""
    place = folder(project, gid)
    name = time.strftime("qlds-%Y%m%d-%H%M%S.tar.gz")
    temp = place / (name + ".tmp")
    owner = project.stat()
    contents = []

    def add(name, data, like=None):
        member = tarfile.TarInfo(name)
        member.size, member.mtime, member.mode = len(data), int(time.time()), 0o600
        if like:
            member.mode, member.uid, member.gid, member.mtime = like.st_mode & 0o777, like.st_uid, like.st_gid, int(like.st_mtime)
        contents.append(name)
        archive.addfile(member, io.BytesIO(data))

    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with open(descriptor, "wb") as file, tarfile.open(fileobj=file, mode="w:gz") as archive:
            for path_name, path in project_files(project):
                add("project/" + path_name, path.read_bytes(), path.stat())
            # Edits of the files that belong to the project, to be looked at by a human.
            changes = git(project, "diff", "HEAD")
            if changes:
                add("changes.patch", changes)
            if FILTER.is_file():
                add("host/xdp-rate-limit.json", FILTER.read_bytes())
            panel, redis = container(project, "monitor"), container(project, "redis")
            if panel:
                add("panel.tar", in_panel(panel[0], SAVE))
            if redis:
                if redis[1] == "running":
                    docker("exec", redis[0], "redis-cli", "SAVE")
                # Without a file yet there is nothing to keep.
                with suppress(BackupError):
                    add("redis.tar", docker("cp", f"{redis[0]}:/data/dump.rdb", "-"))
            commit = git(project, "rev-parse", "HEAD").decode().strip()
            add("manifest.json", json.dumps(dict(version=VERSION, time=time.time(), commit=commit, uid=owner.st_uid, gid=owner.st_gid, files=contents[:]), indent=1).encode())
        os.chown(temp, owner.st_uid, gid)
        os.chmod(temp, 0o640)
        os.replace(temp, place / name)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    for old in saved(project)[KEEP:]:
        if place / old["name"] != needed:
            (place / old["name"]).unlink(missing_ok=True)
    logging.info("Backup: %s", name)
    return name


def unpack(path):
    """(manifest, {name: (data, mode, uid, gid)}) of a backup. Refuses anything it would not have made."""
    files = {}
    try:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive:
                parts = PurePosixPath(member.name).parts
                if not member.isfile() or member.name.startswith("/") or ".." in parts or parts[:2] == ("project", ".git") or "\\" in member.name:
                    raise BackupError(f"Not a file of a backup: {member.name[:80]}")
                files[member.name] = archive.extractfile(member).read(), member.mode & 0o777, member.uid, member.gid
        manifest = json.loads(files["manifest.json"][0])
        if manifest["version"] != VERSION:
            raise BackupError("The backup was made by a newer version, update the project first")
    except (tarfile.TarError, OSError, EOFError, KeyError, ValueError) as error:
        raise BackupError(f"Not a backup: {error}") from None
    return manifest, files


def put_files(project, manifest, files):
    """The files of the project. The servers of today step aside, or two would share a port."""
    owner, present = project.stat(), project / "instances"
    tracked = set(git(project, "ls-files", "-z").decode(errors="surrogateescape").split("\0")) - {".env"}
    if present.is_dir() and any(name.startswith("project/instances/") for name in files):
        aside = project / FOLDER / time.strftime("instances-%Y%m%d-%H%M%S")
        shutil.move(present, aside)
        present.mkdir(mode=0o755)
        os.chown(present, owner.st_uid, owner.st_gid)
    for name, (data, mode, uid, gid) in files.items():
        if not name.startswith("project/"):
            continue
        path = project / name.partition("/")[2]
        if name.partition("/")[2] in tracked:
            print(f"Left as it is, now a file of the project: {name.partition('/')[2]}")
            continue
        missing = [parent for parent in path.parents if not parent.exists()]
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in missing:
            os.chown(parent, owner.st_uid, owner.st_gid)
            # The games read their files as another user.
            os.chmod(parent, 0o755)
        path.unlink(missing_ok=True)
        # Closed to others until it gets its mode.
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as file:
            file.write(data)
        # The owner of the project may have another number on this host.
        os.chown(path, owner.st_uid if uid == manifest["uid"] else uid, owner.st_gid if gid == manifest["gid"] else gid)
        os.chmod(path, mode)


def restore(project, gid, path, agreed):
    import control
    manifest, files = unpack(path)
    made = time.strftime("%Y-%m-%d %H:%M", time.localtime(manifest["time"]))
    print(f"The backup of {made}, version {manifest['commit'][:7]}: {sum(name.startswith('project/') for name in files)} files,"
          f" panel: {'yes' if 'panel.tar' in files else 'no'}, permissions and bans: {'yes' if 'redis.tar' in files else 'no'}.")
    if not agreed:
        print("All the servers and the panel stop, their present settings and data are replaced.")
        if input("Go on? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
            raise BackupError("Nothing was changed")
    print(f"The present state is saved first: {FOLDER}/{create(project, gid, path)}")
    # It would write to the same files.
    subprocess.run(["systemctl", "stop", control.UNIT], check=False)
    try:
        control.compose("--profile", "*", "stop")
        put_files(project, manifest, files)
        control.write_compose()
        control.compose("create", "--no-recreate", "redis", "monitor")
        if "redis.tar" in files:
            docker("cp", "-", f"{container(project, 'redis')[0]}:/data", data=files["redis.tar"][0])
        if "panel.tar" in files:
            in_panel(container(project, "monitor")[0], LOAD, files["panel.tar"][0])
    finally:
        subprocess.run([sys.executable, "-B", str(project / "control/control.py"), "install"], check=True)
        control.compose("up", "-d", "--no-deps", "redis", "monitor")
    print("Restored. Start the servers in the panel, its password is that of the backup.")
    if any(name.startswith("project/geoblock/") for name in files):
        print("If the geo-block is on, save it once in the panel: the rules are still those of before.")
    for name, text in (("changes.patch", "edits of files of the project"), ("host/xdp-rate-limit.json", "settings of the XDP filter")):
        if name in files:
            print(f"Not applied, look at it yourself: {name} in the backup, {text}.")


def main():
    import control
    project, arguments = control.PROJECT, [argument for argument in sys.argv[1:] if argument != "--yes"]
    if arguments[:1] not in (["create"], ["restore"]) or len(arguments) != (1 if arguments[0] == "create" else 2):
        sys.exit("Usage: sudo python3 control/backup.py create | restore FILE [--yes]")
    if os.geteuid() != 0:
        sys.exit("Run as root, with sudo")
    try:
        if arguments[0] == "create":
            print(project / FOLDER / create(project, control.monitor_gid()))
        else:
            restore(project, control.monitor_gid(), Path(arguments[1]).resolve(), "--yes" in sys.argv)
    except (BackupError, control.DockerError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
