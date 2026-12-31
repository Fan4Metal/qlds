"""Permissions and bans of the players for the monitoring panel. Used by control.py.

minqlx keeps both in Redis, every server in a database of its own. The records here are those of
its commands !setperm and !ban, see minqlx-plugins/ban.py: minqlx looks at them each time, so
they work at once. The game has a list of its own, access.txt, one for all the servers. It reads
the file at every change of the map.
"""
import re
import socket
import time

STEAM = re.compile("7656119[0-9]{10}")
KEY = "minqlx:players:{}"
# What the ban plugin writes and reads. The containers of the games are in UTC.
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
LEVELS = range(6)
# May not be banned, as in the plugin.
MASTER = 5
ROLES = ("", "mod", "admin")
SHORTEST, LONGEST = 60, 50 * 366 * 86400
REASON_LENGTH = 100
# The reason is a part of a command for the client.
FORBIDDEN = set('"\\;%')
ENTRY = re.compile(r"^[ \t]*(7656119[0-9]{10})[ \t]*\|[ \t]*(admin|mod|ban)\b.*$", re.M | re.I)


class PeopleError(Exception):
    pass


class Redis:
    """As much of a client as is needed here."""

    def __init__(self, address):
        try:
            self.socket = socket.create_connection((address, 6379), 5)
        except OSError as error:
            raise PeopleError(f"Redis does not answer: {error}") from None
        self.file = self.socket.makefile("rb")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()
        self.socket.close()

    def __call__(self, *arguments):
        parts = [str(argument).encode("utf-8", "surrogateescape") for argument in arguments]
        try:
            self.socket.sendall(b"*%d\r\n" % len(parts) + b"".join(b"$%d\r\n%s\r\n" % (len(part), part) for part in parts))
            answer = self.read()
        except (OSError, ValueError) as error:
            raise PeopleError(f"Redis does not answer: {error}") from None
        if isinstance(answer, PeopleError):
            raise answer
        return answer

    def read(self):
        line = self.file.readline()
        if not line.endswith(b"\r\n"):
            raise ValueError("the connection is closed")
        kind, value = line[:1], line[1:-2].decode("utf-8", "replace")
        if kind == b"-":
            return PeopleError(f"Redis: {value}")
        if kind == b":":
            return int(value)
        if kind == b"$":
            size = int(value)
            return None if size < 0 else self.file.read(size + 2)[:-2].decode("utf-8", "replace")
        if kind == b"*":
            return None if int(value) < 0 else [self.read() for _ in range(int(value))]
        return value

    def together(self, commands):
        """All of them or none."""
        self("MULTI")
        for command in commands:
            self(*command)
        failed = next((answer for answer in self("EXEC") if isinstance(answer, PeopleError)), None)
        if failed:
            raise failed

    def keys(self, pattern):
        cursor, found = "0", set()
        while True:
            cursor, keys = self("SCAN", cursor, "MATCH", pattern, "COUNT", 1000)
            found.update(keys)
            if cursor == "0":
                return sorted(found)


def active(redis, steam, now):
    """[(number, end)] of the bans in force, the longest last."""
    rows = redis("ZRANGEBYSCORE", KEY.format(steam) + ":bans", now, "+inf", "WITHSCORES")
    return [(number, float(end)) for number, end in zip(rows[::2], rows[1::2])]


def clean(text):
    return "".join(char for char in re.sub(r"\^[0-7]", "", text or "") if char.isprintable())[:64]


def listing(redis, databases, owners, access, now=None):
    """{Steam ID: name, levels and bans by ports, whether an owner, the role of the game}.
    `databases` is {number: ports}, `owners` is {port: Steam ID}."""
    now, people = now or time.time(), {}

    def person(steam):
        return people.setdefault(steam, dict(name="", levels={}, bans={}, owner=[], role=""))

    for database, ports in databases.items():
        redis("SELECT", database)
        found = set()
        for key in redis.keys(KEY.format("*") + ":permission"):
            steam, level = key.split(":")[2], redis("GET", key)
            if STEAM.fullmatch(steam) and level and level.isdecimal() and int(level):
                person(steam)["levels"].update({port: int(level) for port in ports})
                found.add(steam)
        for key in redis.keys(KEY.format("*") + ":bans"):
            steam = key.split(":")[2]
            bans = STEAM.fullmatch(steam) and active(redis, steam, now)
            if bans:
                number, end = bans[-1]
                reason = clean(redis("HGET", f"{key}:{number}", "reason"))
                person(steam)["bans"].update({port: dict(end=end, reason=reason) for port in ports})
                found.add(steam)
        for steam in found.union(owner for port, owner in owners.items() if port in ports):
            name = redis("LINDEX", KEY.format(steam), 0) if redis("TYPE", KEY.format(steam)) == "list" else None
            if STEAM.fullmatch(steam) and name:
                person(steam)["name"] = clean(name)
    for port, steam in owners.items():
        if STEAM.fullmatch(steam):
            person(steam)["owner"].append(port)
    for steam, role in roles(access).items():
        person(steam)["role"] = role
    # The names of those who are only in access.txt.
    for database in databases:
        redis("SELECT", database)
        for steam, values in people.items():
            if not values["name"] and redis("TYPE", KEY.format(steam)) == "list":
                values["name"] = clean(redis("LINDEX", KEY.format(steam), 0))
    return people


def roles(access):
    return {steam: role.lower() for steam, role in ENTRY.findall(access)}


def with_role(access, steam, role):
    """The text of access.txt with another role of one player, everything else stays."""
    if roles(access).get(steam, "") == role:
        return access
    lines, done = [], False
    for line in access.split("\n"):
        entry = ENTRY.match(line)
        if entry and entry[1] == steam:
            if done or not role:
                continue
            line, done = f"{steam}|{role}" + ("\r" if line.endswith("\r") else ""), True
        lines.append(line)
    text = "\n".join(lines)
    if role and not done:
        text += ("" if text.endswith("\n") or not text else "\n") + f"{steam}|{role}\n"
    return text


def check(form, databases):
    """The databases a request is about."""
    ports = form.get("ports")
    if not isinstance(form.get("steam"), str) or not STEAM.fullmatch(form["steam"]):
        raise PeopleError("Not a SteamID64")
    known = {port for listed in databases.values() for port in listed}
    if not isinstance(ports, list) or not all(type(port) is int and port in known for port in ports):
        raise PeopleError("Unknown server")
    return [database for database, listed in databases.items() if set(listed) & set(ports)]


def ban(redis, form, databases, owners):
    chosen, steam = check(form, databases), form["steam"]
    seconds, reason = form.get("seconds"), form.get("reason")
    if not chosen:
        raise PeopleError("Choose a server")
    if type(seconds) is not int or not SHORTEST <= seconds <= LONGEST:
        raise PeopleError("Wrong length of the ban")
    if not isinstance(reason, str) or len(reason) > REASON_LENGTH or not reason.isprintable() or FORBIDDEN & set(reason):
        raise PeopleError(f"The reason: up to {REASON_LENGTH} characters without quotes, semicolons, percents and backslashes")
    now, base, numbers = time.time(), KEY.format(steam) + ":bans", {}
    for database in chosen:
        redis("SELECT", database)
        if redis("GET", KEY.format(steam) + ":permission") == str(MASTER) or steam in (owners.get(port) for port in databases[database]):
            raise PeopleError(f"Has all the permissions on {databases[database][0]}, take them away first")
        numbers[database] = redis("ZCARD", base)
    for database, number in numbers.items():
        redis("SELECT", database)
        # The plugin tells about the longest one, so the new one takes the place of the others.
        redis.together([*lift(redis, steam, now), ("ZADD", base, now + seconds, number),
                        ("HSET", f"{base}:{number}", "expires", time.strftime(TIME_FORMAT, time.gmtime(now + seconds)), "reason", reason.strip(),
                         "issued", time.strftime(TIME_FORMAT, time.gmtime(now)), "issued_by", "panel")])


def lift(redis, steam, now):
    """The commands that end the bans of a player, as !unban does it."""
    return [("ZADD", KEY.format(steam) + ":bans", 0, number) for number, _ in active(redis, steam, now)]


def unban(redis, form, databases):
    for database in check(form, databases):
        redis("SELECT", database)
        commands = lift(redis, form["steam"], time.time())
        if commands:
            redis.together(commands)


def set_level(redis, form, databases):
    chosen, level = check(form, databases), form.get("level")
    if type(level) is not int or level not in LEVELS:
        raise PeopleError("The level must be from 0 to 5")
    if not chosen:
        raise PeopleError("Choose a server")
    for database in chosen:
        redis("SELECT", database)
        redis("SET", KEY.format(form["steam"]) + ":permission", level)
