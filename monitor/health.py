"""Sample host CPU and memory and keep a bounded, private timeline of availability events."""
from collections import deque
import json
import math
from pathlib import Path
import sqlite3
import statistics

RETENTION = 30 * 86400
HIGH = 95


def counters():
    result = {}
    with Path("/proc/stat").open() as stream:
        for line in stream:
            if not line.startswith("cpu"):
                break
            key, *raw = line.split()
            # Guest times are already included in user/nice. Treat I/O wait
            # and hypervisor steal separately from work performed by this VM.
            user, nice, system, idle, wait, irq, softirq, steal = map(int, raw[:8])
            busy = user + nice + system + irq + softirq
            result[key] = (busy, idle + wait + steal, steal)
    return result


def rates(prev, current):
    usage = {}
    for key in prev.keys() & current.keys():
        work, rest, steal = (a-b for a, b in zip(current[key], prev[key]))
        total = work + rest
        if total > 0 and min(work, rest, steal) >= 0:
            # Do not round a partial sample up to an apparent 100%.
            usage[key] = (work * 1000 // total / 10, steal * 1000 // total / 10)
    if "cpu" not in usage:
        return None
    host, steal = usage.pop("cpu")
    return dict(host=host, core=max((v[0] for v in usage.values()), default=None), steal=steal)


def memory(path=Path("/proc/meminfo")):
    """Host memory and swap as [used, total] in bytes, or None."""
    try:
        size = {}
        for line in path.read_text().splitlines():
            key, value, *_ = line.split()
            size[key] = int(value) * 1024
        # MemAvailable counts the page cache that can be dropped as free.
        return dict(ram=[size["MemTotal:"] - size["MemAvailable:"], size["MemTotal:"]],
                    swap=[size["SwapTotal:"] - size["SwapFree:"], size["SwapTotal:"]])
    except (OSError, ValueError, KeyError):
        return None


class Health:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS events(
                id TEXT PRIMARY KEY, kind TEXT, start REAL, end REAL, peak_at REAL,
                port INTEGER, name TEXT, reason TEXT, host REAL, core REAL, players INTEGER, steam TEXT,
                ping REAL, ping_max REAL, silent REAL
            );
            CREATE INDEX IF NOT EXISTS by_end ON events(end);
            -- Earlier versions also logged restarts of empty servers.
            DELETE FROM events WHERE kind='gap' AND players=0;
        """)
        # Databases made before the panel had player cards and kept the ping.
        known = {c[1] for c in self.db.execute("PRAGMA table_info(events)")}
        for column, kind in (("steam", "TEXT"), ("ping", "REAL"), ("ping_max", "REAL"), ("silent", "REAL")):
            if column not in known:
                self.db.execute(f"ALTER TABLE events ADD COLUMN {column} {kind}")
        self.last = None
        self.last_time = 0
        self.cpu = None
        self.recent = deque(maxlen=40)
        self.episode = None
        self.servers = {}
        self.pings = {}
        self.cleanup = 0

    def _save_peak(self):
        e = self.episode
        self.db.execute("""
            INSERT OR REPLACE INTO events(id,kind,start,end,peak_at,host,core)
            VALUES (?, 'cpu', ?, ?, ?, ?, ?)
        """, (e["id"], e["start"], e["end"], e["peak_at"], e["host"], e["core"]))
        e["saved"] = e["end"]

    def sample(self, now, current):
        start = self.last_time
        dt = now - start
        self.cpu = rates(self.last, current) if self.last and 0 < dt <= 3 else None
        self.last_time, self.last = now, current
        if not self.cpu:
            self.recent.clear()
        else:
            self.recent.append((start, now, self.cpu))
        if self.cpu and max(self.cpu["host"], self.cpu["core"] or 0) >= HIGH:
            host, core = self.cpu["host"], self.cpu["core"]
            if not self.episode:
                self.episode = dict(id=f"cpu:{start}", start=start, end=now, peak_at=now,
                                    host=host, core=core)
                self._save_peak()
            else:
                e = self.episode
                e["end"] = now
                higher = host > e["host"] or (core or 0) > (e["core"] or 0)
                if host > e["host"] or (host == e["host"] and (core or 0) > (e["core"] or 0)):
                    e["peak_at"] = now
                e["host"] = max(e["host"], host)
                if core is not None:
                    e["core"] = max(e["core"] or 0, core)
                if higher or now - e["saved"] >= 10:
                    self._save_peak()
        elif self.episode:
            self._save_peak()
            self.episode = None

    def _peaks(self, t):
        window = [cpu for begin, end, cpu in self.recent if begin <= t and end > t-30]
        return tuple(max((c[k] for c in window if c[k] is not None), default=None)
                     for k in ("host", "core"))

    def _connection(self, port, steam, stamp):
        """Usual and highest ping of the last minute with answers and the seconds without them.
        The game shows 999 for a client that does not answer."""
        samples = [(t, ping) for t, ping in self.pings.get(port, {}).get(steam, ())
                   if t <= stamp and isinstance(ping, (int, float)) and 0 < ping < 999]
        if not samples:
            return None, None, None
        last = samples[-1][0]
        recent = [ping for t, ping in samples if t > last - 60]
        return statistics.median(recent), max(recent), stamp - last

    def _server(self, now, server):
        port = server["port"]
        prev = self.servers.get(port)
        if not server["online"]:
            self.pings.pop(port, None)
            if prev:
                self.servers.pop(port)
            # Nobody is affected when an empty server goes silent. Repeated restarts of
            # a broken one would push real events out of the bounded log.
            if prev and prev[1] and not (server.get("control") or {}).get("expected"):
                self.db.execute("""
                    INSERT OR IGNORE INTO events(id,kind,start,end,port,host,core,players)
                    VALUES (?, 'gap', ?, ?, ?, ?, ?, ?)
                """, (f"gap:{port}:{prev[0]}", now, now, port, *self._peaks(now), prev[1]))
            return
        if prev and prev[0] == server["time"]:
            return
        previous_stamp = prev[0] if prev else 0
        # The game reports a departure by nickname. Look the account up among those
        # who were just there, unless several of them share the name.
        accounts = dict(prev[2]) if prev else {}
        for p in server["players"]:
            accounts[p.get("steam")] = p.get("name")
        # Three minutes at a snapshot in three seconds, enough to outlast the timeout.
        pings = self.pings[port] = {steam: seen for steam, seen in self.pings.get(port, {}).items()
                                    if server["time"] - seen[-1][0] <= 90}
        for p in server["players"]:
            pings.setdefault(p.get("steam"), deque(maxlen=60)).append((server["time"], p.get("ping")))
        for event in server.get("disconnects", []):
            stamp = event["time"]
            if stamp < previous_stamp or not math.isfinite(stamp) or not -1 <= now-stamp <= 90:
                continue
            who = [steam for steam, name in accounts.items() if steam and name and name[:64] == event["name"][:64]]
            self.db.execute("""
                INSERT OR IGNORE INTO events(id,kind,start,end,port,name,reason,host,core,steam,
                                             ping,ping_max,silent)
                VALUES (?, 'disconnect', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (f"dc:{port}:{event['id']}", stamp, stamp, port, event["name"][:64],
                  event["reason"], *self._peaks(stamp), who[0] if len(who) == 1 else None,
                  *(self._connection(port, who[0], stamp) if len(who) == 1 else (None,) * 3)))
        self.servers[port] = server["time"], len(server["players"]), {
            p.get("steam"): p.get("name") for p in server["players"]}

    def unbanned(self, now, names):
        # The address stays out of the journal, the filter has it in its own log.
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO events(id,kind,start,end,name) VALUES (?, 'unban', ?, ?, ?)",
                            (f"unban:{now}:{names}", now, now, names or None))

    def unbanned_all(self, at, count):
        """Every ban was lifted at once. The filter repeats it in each snapshot."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO events(id,kind,start,end,reason) VALUES (?, 'unban', ?, ?, ?)",
                            (f"unban:all:{at}", at, at, str(count)))

    def filter_changed(self, now, changes):
        """Settings of the filter as {key: [before, after]}."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO events(id,kind,start,end,reason) VALUES (?, 'filter', ?, ?, ?)",
                            (f"filter:{now}", now, now, json.dumps(changes)))

    def server_actions(self, now, actions):
        """Finished requests to start, stop or restart a server. They are repeated for a while."""
        with self.db:
            for entry in actions:
                if now - entry["end"] < 86400:
                    details = [entry["ports"], *entry["details"]] if "details" in entry else []
                    self.db.execute("""INSERT OR IGNORE INTO events(id,kind,start,end,port,name,steam,reason)
                                       VALUES (?, 'server', ?, ?, ?, ?, ?, ?)""",
                                    (f"server:{entry['id']}", entry["time"], entry["end"], entry["port"], entry.get("name"), entry.get("steam"),
                                     json.dumps([entry["action"], entry["error"], *details])))

    def message(self, sent):
        """What the administrator wrote to the players."""
        ports = sent["ports"]
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO events(id,kind,start,end,port,reason)
                               VALUES (?, 'server', ?, ?, ?, ?)""",
                            (f"message:{sent['id']}", sent["time"], sent["time"], ports[0] if len(ports) == 1 else None,
                             json.dumps(["say", None, sent["text"], ports])))

    def update(self, now, servers):
        with self.db:
            if now - self.last_time >= 1 or now < self.last_time:
                try:
                    current = counters()
                except (OSError, ValueError):
                    current = {}
                self.sample(now, current)
            for server in servers:
                self._server(now, server)
            if now >= self.cleanup:
                self.db.execute("DELETE FROM events WHERE end < ?", (now - RETENTION,))
                self.db.execute("""DELETE FROM events WHERE rowid IN
                    (SELECT rowid FROM events ORDER BY end DESC LIMIT -1 OFFSET 10000)""")
                self.cleanup = now + 3600
        return self.cpu


# A client that lost its connection is dropped only after a timeout.
AFTERMATH = 60
LOST = "reason IN ('timeout','lost')"
# Told by the control service among the actions, but nobody asked for it.
CRASH = """reason LIKE '["crash"%'"""
KINDS = {"all": "1", "problems": f"(kind NOT IN ('disconnect','unban','filter','server') OR {LOST} OR {CRASH})",
         "attack": "0", "disconnect": "kind='disconnect'", "cpu": "kind='cpu'", "gap": "kind='gap'",
         "unban": "kind='unban'", "filter": "kind='filter'", "server": "kind='server'"}


def marks(path, since, until, incidents):
    """Attacks, lost connections and silent servers to overlay on a chart."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        lost = db.execute(f"""
            SELECT start, kind, port, name, reason, players, steam, ping, ping_max, silent FROM events
            WHERE end >= ? AND start BETWEEN ? AND ? AND (kind='gap' OR {LOST})
            ORDER BY start DESC LIMIT 2000
        """, (since, since, until)).fetchall()
    finally:
        db.close()
    return dict(attacks=[(i["start"], i["end"], i["peak_mbps"], i["peak_pps"]) for i in incidents
                         if i["end"] >= since and i["start"] <= until], lost=lost[::-1])


def losses(path, start, end):
    """[port, lost connections, players who quit] of every server during an attack and right after it."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return db.execute(f"""
            SELECT port, count(CASE WHEN {LOST} THEN 1 END), count(CASE WHEN reason='quit' THEN 1 END)
            FROM events WHERE kind='disconnect' AND (reason='quit' OR {LOST}) AND end BETWEEN ? AND ?
            GROUP BY 1 ORDER BY 2 DESC, 3 DESC, 1
        """, (start, end + AFTERMATH)).fetchall()
    finally:
        db.close()


def troubles(path, since, until):
    """How many connections were lost in a period and how many times a server with players fell silent."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return db.execute(f"""
            SELECT count(CASE WHEN {LOST} THEN 1 END), count(CASE WHEN kind='gap' THEN 1 END)
            FROM events WHERE end >= ? AND end < ?
        """, (since, until)).fetchone()
    finally:
        db.close()


def usual_quits(path, start, end, now, incidents):
    """How many players quit in the same time right before an attack, None if another attack was then."""
    since = 2 * start - min(end + AFTERMATH, now)
    if any(i["start"] < start and i["end"] + AFTERMATH > since for i in incidents):
        return None
    return sum(left for _, _, left in losses(path, since, start - AFTERMATH))


def departures(path, steam):
    """Disconnections of one player kept in the journal, newest first."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return db.execute("""
            SELECT start, port, reason FROM events
            WHERE kind='disconnect' AND steam = ? ORDER BY start DESC LIMIT 1000
        """, (steam,)).fetchall()
    finally:
        db.close()


def timeline(path, now, hours, kind, page, incidents=()):
    """One page of the journal, newest first, with attacks merged in."""
    since = now - hours * 3600
    # The course of an attack and its cities are for the report about it.
    attacks = [{**{key: value for key, value in i.items() if key not in ("series", "cities")}, "kind": "attack"}
               for i in incidents if i["end"] >= since]
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        counts = db.execute(f"""
            SELECT count(*) AS total,
                   count(CASE WHEN {KINDS["problems"]} THEN 1 END) AS problems,
                   count(CASE WHEN kind='cpu' THEN 1 END) AS cpu,
                   count(CASE WHEN kind='unban' THEN 1 END) AS unbans,
                   count(CASE WHEN kind='filter' THEN 1 END) AS filters,
                   count(CASE WHEN kind='server' THEN 1 END) AS actions,
                   count(CASE WHEN kind='disconnect' THEN 1 END) AS disconnects,
                   count(CASE WHEN reason='timeout' THEN 1 END) AS timeouts,
                   count(CASE WHEN kind='gap' THEN 1 END) AS gaps,
                   count(CASE WHEN kind='cpu' AND host=100 THEN 1 END) AS full,
                   count(CASE WHEN kind='cpu' AND core=100 THEN 1 END) AS core_full
            FROM events WHERE end >= ?
        """, (since,)).fetchone()
        rows = db.execute(f"""
            SELECT kind,start,end,peak_at,port,name,reason,host,core,players,steam,
                   ping,ping_max,silent
            FROM events WHERE end >= ? AND {KINDS[kind]}
            ORDER BY end DESC, rowid DESC LIMIT ?
        """, (since, page*50 + 51)).fetchall()
    finally:
        db.close()
    rows = [dict(row, attack=any(a["start"] <= row["end"] and row["start"] <= a["end"] + AFTERMATH
                                 for a in attacks)) for row in rows]
    if kind in ("all", "problems", "attack"):
        rows = sorted(rows + attacks, key=lambda row: -row["end"])
    rows = rows[page*50:page*50 + 51]
    for row in rows:
        if row["kind"] == "attack":
            gone = losses(path, row["start"], row["end"])
            row["lost"], row["left"] = sum(g[1] for g in gone), sum(g[2] for g in gone)
    counts = dict(counts, attacks=len(attacks), total=counts["total"] + len(attacks),
                  problems=counts["problems"] + len(attacks))
    return dict(counts=counts, more=len(rows) > 50, rows=rows[:50])
