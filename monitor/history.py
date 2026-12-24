"""Minute-by-minute traffic peaks and player counts, kept across restarts."""
import json
import sqlite3

RETENTION = 30 * 86400
# Period: its length and the width of one chart bucket, in seconds.
PERIODS = {"5m": (300, 60), "1h": (3600, 60), "24h": (86400, 300),
           "7d": (7 * 86400, 1800), "30d": (30 * 86400, 7200)}
METRICS = ("mbps", "pps")


class History:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS minutes(
                ts INTEGER PRIMARY KEY, mbps_pass REAL, mbps_drop REAL,
                pps_pass REAL, pps_drop REAL, online INTEGER, servers TEXT
            );
        """)
        self.start(None)

    def start(self, minute):
        self.minute = minute
        self.peaks = [None, None]
        self.online = {}

    def add(self, now, tick, servers):
        """Collect one observation. `tick` is a new network sample or None."""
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
        for server in servers:
            if server["online"]:
                self.online[server["port"]] = sum(p["team"] != "spectator" for p in server["players"])

    def flush(self):
        if not any(self.peaks) and not self.online:
            return
        traffic = [value for peak in self.peaks for value in (peak[1:] if peak else (None, None))]
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO minutes VALUES (?,?,?,?,?,?,?)", (
                self.minute, *traffic, sum(self.online.values()) if self.online else None,
                json.dumps(self.online) if self.online else None))
            self.db.execute("DELETE FROM minutes WHERE ts < ?", (self.minute - RETENTION,))


def report(path, now, period, metric):
    """Peak traffic and peak number of players in every bucket of the period."""
    if metric not in METRICS:
        raise ValueError("Unknown metric")
    length, step = PERIODS[period]
    since = int((now - length) // step) * step
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        # SQLite takes the bare columns from the row that holds the maximum.
        traffic = db.execute(f"""
            SELECT ts/?*?, {metric}_pass, {metric}_drop,
                   max({metric}_pass + coalesce({metric}_drop, 0))
            FROM minutes WHERE ts >= ? AND {metric}_pass IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (step, step, since)).fetchall()
        online = db.execute("""
            SELECT ts/?*?, max(online), servers
            FROM minutes WHERE ts >= ? AND online IS NOT NULL GROUP BY 1 ORDER BY 1
        """, (step, step, since)).fetchall()
    finally:
        db.close()
    return dict(step=step, traffic=[row[:3] for row in traffic],
                online=[(t, n, json.loads(servers)) for t, n, servers in online])
