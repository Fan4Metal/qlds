"""Minute-by-minute traffic peaks, player counts and host load, kept across restarts."""
import json
import sqlite3

RETENTION = 30 * 86400
# How many days the time on the maps is kept, and how many of them the list of maps shows.
MAP_DAYS = 365
MAP_PERIOD = 90
# Period: its length and the width of one chart bucket, in seconds.
PERIODS = {"5m": (300, 60), "30m": (1800, 60), "1h": (3600, 60), "24h": (86400, 300),
           "7d": (7 * 86400, 1800), "30d": (30 * 86400, 7200)}
METRICS = ("mbps", "pps")


def window(period, now):
    """Start, end and bucket width of a named period or of "START-END" in Unix time."""
    if period in PERIODS:
        length, step = PERIODS[period]
        # One more bucket leads the line to the left edge of the chart.
        since, until = now - length - step, now
    else:
        since, until = map(int, period.split("-"))
        length = until - since
        if not 0 < length <= 2 * RETENTION:
            raise ValueError("Wrong period")
        # A chart asks for twice the visible time to have something to scroll to.
        step = next(step for _, step in PERIODS.values() if length <= 720 * step)
    return int(since // step) * step, until, step


class History:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS minutes(
                ts INTEGER PRIMARY KEY, mbps_pass REAL, mbps_drop REAL,
                pps_pass REAL, pps_drop REAL, online INTEGER, servers TEXT,
                cpu REAL, core REAL, ram REAL
            );
            CREATE TABLE IF NOT EXISTS maps(
                day INTEGER, port INTEGER, map TEXT, minutes INTEGER, PRIMARY KEY(day, port, map)
            ) WITHOUT ROWID;
        """)
        # Databases made before the panel kept the host load.
        known = {c[1] for c in self.db.execute("PRAGMA table_info(minutes)")}
        for column in ("cpu", "core", "ram"):
            if column not in known:
                self.db.execute(f"ALTER TABLE minutes ADD COLUMN {column} REAL")
        self.start(None)

    def start(self, minute):
        self.minute = minute
        self.peaks = [None, None]
        self.online = {}
        self.maps = {}
        self.load = ([], [], [])

    def add(self, now, tick, servers, load=None):
        """Collect one observation. `tick` is a new network sample or None,
        `load` new percentages of the CPU, its busiest core and memory."""
        minute = int(now // 60) * 60
        if minute != self.minute:
            self.flush()
            self.start(minute)
        if tick:
            for i in range(2):
                # PASS and DROP of a peak belong to the same tick.
                drop = tick["drop"][i] if tick["drop"] else None
                peak = tick["pass"][i] + (drop or 0), tick["pass"][i], drop
                if self.peaks[i] is None or peak[0] > self.peaks[i][0]:
                    self.peaks[i] = peak
        for values, value in zip(self.load, load or ()):
            if value is not None:
                values.append(value)
        for server in servers:
            if server["online"]:
                self.online[server["port"]] = sum(p["team"] != "spectator" for p in server["players"])
                self.maps[server["port"]] = server.get("map")

    def flush(self):
        if not any(self.peaks) and not self.online and not any(self.load):
            return
        traffic = [value for peak in self.peaks for value in (peak[1:] if peak else (None, None))]
        with self.db:
            self.db.execute("""
                INSERT OR REPLACE INTO minutes(ts, mbps_pass, mbps_drop, pps_pass, pps_drop,
                                               online, servers, cpu, core, ram)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (self.minute, *traffic, sum(self.online.values()) if self.online else None,
                  json.dumps(self.online) if self.online else None,
                  # A minute is averaged: one-second bursts are normal here.
                  *(round(sum(v) / len(v), 1) if v else None for v in self.load)))
            self.db.execute("DELETE FROM minutes WHERE ts < ?", (self.minute - RETENTION,))
            # Only the minutes with a game.
            day = self.minute // 86400
            self.db.executemany("""
                INSERT INTO maps VALUES (?,?,?,1) ON CONFLICT DO UPDATE SET minutes = minutes + 1
            """, [(day, port, name.lower()) for port, name in self.maps.items() if name and self.online[port]])
            self.db.execute("DELETE FROM maps WHERE day < ?", (day - MAP_DAYS,))


def played(path, port, now):
    """{map: minutes} with people in the game on this server."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT map, sum(minutes) FROM maps WHERE port = ? AND day > ? GROUP BY 1",
                               (port, now // 86400 - MAP_PERIOD)))
    finally:
        db.close()


def activity(path, since):
    """The highest number of players with its time and the average one of every hour."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        # SQLite takes the bare column from the row that holds the maximum.
        peak = db.execute("SELECT max(online), ts FROM minutes WHERE ts >= ?", (since,)).fetchone()
        hours = db.execute("""
            SELECT ts/3600, round(avg(online), 2), count(*) FROM minutes
            WHERE ts >= ? AND online IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (since,)).fetchall()
    finally:
        db.close()
    return dict(peak=peak if peak[0] else None, hours=hours, days=RETENTION // 86400)


def busiest(path, since, until):
    """The highest number of players in a period and its minute, None without records."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        # SQLite takes the bare column from the row that holds the maximum.
        row = db.execute("SELECT max(online), ts FROM minutes WHERE ts >= ? AND ts < ?", (since, until)).fetchone()
    finally:
        db.close()
    return row if row[0] is not None else None


def around(path, start, end):
    """Players and load of the host during an attack, and its traffic by minutes."""
    first = int(start // 60) * 60
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        before = db.execute("""
            SELECT online FROM minutes WHERE ts BETWEEN ? AND ? AND online IS NOT NULL ORDER BY ts DESC LIMIT 1
        """, (first - 300, first - 60)).fetchone()
        # Players drop out only after a timeout.
        least = db.execute("SELECT min(online) FROM minutes WHERE ts BETWEEN ? AND ?", (first, end + 60)).fetchone()
        load = db.execute("SELECT max(cpu), max(core) FROM minutes WHERE ts BETWEEN ? AND ?", (first, end)).fetchone()
        points = db.execute("""
            SELECT ts + 30, mbps_pass, mbps_drop, pps_pass, pps_drop FROM minutes
            WHERE ts BETWEEN ? AND ? AND mbps_pass IS NOT NULL ORDER BY ts
        """, (first, end)).fetchall()
    finally:
        db.close()
    return dict(before=before and before[0], least=least[0], cpu=load[0], core=load[1]), points


def report(path, now, period, metric):
    """Peak traffic, players and busiest minutes of the host in every bucket of the period."""
    if metric not in METRICS:
        raise ValueError("Unknown metric")
    since, until, step = window(period, now)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        # SQLite takes the bare columns from the row that holds the maximum.
        traffic = db.execute(f"""
            SELECT ts/?*?, {metric}_pass, {metric}_drop,
                   max({metric}_pass + coalesce({metric}_drop, 0))
            FROM minutes WHERE ts BETWEEN ? AND ? AND {metric}_pass IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (step, step, since, until)).fetchall()
        online = db.execute("""
            SELECT ts/?*?, max(online), servers
            FROM minutes WHERE ts BETWEEN ? AND ? AND online IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (step, step, since, until)).fetchall()
        load = db.execute("""
            SELECT ts/?*?, max(cpu), max(core), max(ram) FROM minutes
            WHERE ts BETWEEN ? AND ? AND coalesce(cpu, core, ram) IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (step, step, since, until)).fetchall()
    finally:
        db.close()
    return dict(since=since, until=until, step=step, load=load, traffic=[row[:3] for row in traffic],
                online=[(t, n, json.loads(servers)) for t, n, servers in online])
