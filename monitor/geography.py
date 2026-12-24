"""Daily pseudonymous aggregates. Only the monitor owns this SQLite file."""
from collections import Counter
import hashlib
import ipaddress
import re
import secrets
import sqlite3
from pathlib import Path

DENIED = Path("/run/qlds-geoblock/denied")
RULES = Path("/config-geoblock/geoblock.conf")


def policy():
    try:
        # Never execute config from the host.
        match = re.search(r'^GEOBLOCK_COUNTRIES="([a-zA-Z\s]+)"', RULES.read_text(), re.M)
        return match[1].upper().split() if match else None
    except OSError:
        return None


def locate(db, ip):
    if not db or not ip:
        return "??", "", None, None
    try:
        if not ipaddress.ip_address(ip).is_global:
            return "??", "", None, None
        record = db.get(ip) or {}
    except (ValueError, OSError):
        return "??", "", None, None
    country = record.get("country", {}).get("iso_code", "??")
    names = record.get("city", {}).get("names", {})
    city = names.get("ru") or names.get("en") or ""
    loc = record.get("location", {})
    lat, lon = loc.get("latitude"), loc.get("longitude")
    if not city or lat is None or lon is None:
        return country, city, None, None
    return country, city, round(lat, 1), round(lon, 1)


class Geography:
    def __init__(self, path, retention=730):
        if not 1 <= retention <= 36500:
            raise ValueError("Invalid HISTORY_DAYS")
        self.retention = retention
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS secret (key BLOB);
            CREATE TABLE IF NOT EXISTS plays (
                day INTEGER, player BLOB, country TEXT, city TEXT, lat REAL, lon REAL,
                seconds REAL, ping REAL, measured REAL,
                PRIMARY KEY(day, player, country, city)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS player_names (
                player BLOB PRIMARY KEY, name TEXT NOT NULL, seen REAL NOT NULL
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS denied (
                day INTEGER, country TEXT, samples INTEGER,
                PRIMARY KEY(day, country)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS checkpoint (ts INTEGER PRIMARY KEY);
        """)
        key = self.db.execute("SELECT key FROM secret").fetchone()
        if not key:
            with self.db:
                self.db.execute("INSERT INTO secret VALUES (?)", (secrets.token_bytes(32),))
        self.key = self.db.execute("SELECT key FROM secret").fetchone()[0]
        self.last = self.db.execute("SELECT coalesce(max(ts),0) FROM checkpoint").fetchone()[0]
        self.seen = {}
        self.pending = {}
        self.names = {}
        self.next_flush = 0

    def observe(self, servers, lookup):
        current = {}
        for server in servers:
            if not server["online"]:
                continue
            t = server["time"]
            for p in server["players"]:
                if p["team"] == "spectator":
                    continue
                identity = server["port"], p["steam"]
                current[identity] = t
                prev = self.seen.get(identity)
                if prev == t:
                    continue
                dt = t - prev if prev and 0 < t - prev <= 10 else 0
                player = hashlib.blake2b(p["steam"].encode(), key=self.key, digest_size=16).digest()
                name = (p.get("name") or "").strip()
                if name and (player not in self.names or t > self.names[player][1]):
                    self.names[player] = (name, t)
                key = (int(t // 86400), player, *lookup(p["ip"]))
                values = self.pending.setdefault(key, [0, 0, 0])
                values[0] += dt
                if isinstance(p["ping"], (int, float)) and 0 < p["ping"] < 999:
                    values[1] += dt * p["ping"]
                    values[2] += dt
        self.seen = current

    def flush(self, now, lookup):
        if now < self.next_flush:
            return False
        self.next_flush = now + 30
        today = int(now // 86400)
        ts = self.last
        counts = Counter()
        try:
            lines = DENIED.read_text().splitlines()
            stamp = int(lines[0])
            if self.last < stamp <= now and now - stamp <= 150:
                ts = stamp
                counts.update(lookup(ip)[0] for ip in lines[1:1025])
        except (IndexError, ValueError, OSError):
            pass
        with self.db:
            self.db.executemany("""
                INSERT INTO plays VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT DO UPDATE SET seconds=seconds+excluded.seconds,
                    ping=ping+excluded.ping, measured=measured+excluded.measured
            """, [(*key, *v) for key, v in self.pending.items()])
            self.db.executemany("""
                INSERT INTO player_names VALUES (?,?,?)
                ON CONFLICT DO UPDATE SET name=excluded.name, seen=excluded.seen
                WHERE excluded.seen > seen
            """, [(player, *values) for player, values in self.names.items()])
            if ts != self.last:
                self.db.execute("DELETE FROM checkpoint")
                self.db.execute("INSERT INTO checkpoint VALUES (?)", (ts,))
                self.db.executemany("""
                    INSERT INTO denied VALUES (?,?,?)
                    ON CONFLICT DO UPDATE SET samples=samples+excluded.samples
                """, [(ts // 86400, code, n) for code, n in counts.items()])
            self.db.execute("DELETE FROM plays WHERE day < ?", (today - self.retention + 1,))
            self.db.execute("DELETE FROM denied WHERE day < ?", (today - self.retention + 1,))
            self.db.execute("DELETE FROM player_names WHERE seen < ?",
                            ((today - self.retention + 1) * 86400,))
        self.last = ts
        self.names.clear()
        self.pending.clear()
        return True

    @staticmethod
    def report(db, now, days, retention):
        days = min(days or retention, retention)
        since = int(now // 86400) - days + 1
        countries = {cc: [n, sec, ping, 0] for cc, n, sec, ping in db.execute("""
            SELECT country, count(DISTINCT player), sum(seconds), sum(ping)/sum(measured)
            FROM plays WHERE day >= ? GROUP BY country
        """, (since,))}
        for cc, n in db.execute("""
            SELECT country, sum(samples) FROM denied WHERE day >= ? GROUP BY country
        """, (since,)):
            countries.setdefault(cc, [0, 0, None, 0])[3] = n
        cities = db.execute("""
            SELECT country, city, lat, lon, count(DISTINCT player), sum(seconds), sum(ping)/sum(measured)
            FROM plays WHERE day >= ? AND lat IS NOT NULL GROUP BY country, city, lat, lon
            ORDER BY sum(seconds) DESC LIMIT 1000
        """, (since,)).fetchall()
        # One account across all servers and locations. Keep the day count
        # independent of the number of cities visited on the same day.
        players = db.execute("""
            WITH totals AS (
                SELECT player, count(DISTINCT day) AS days, max(day) AS last_day,
                       sum(seconds) AS duration, sum(ping)/sum(measured) AS avg_ping
                FROM plays WHERE day >= ? GROUP BY player
            )
            SELECT substr(hex(t.player),1,12), n.name, t.days, t.duration,
                   t.avg_ping, t.last_day,
                   (SELECT group_concat(place, ' / ') FROM (
                       SELECT DISTINCT CASE WHEN city = '' THEN country
                                            ELSE city || ', ' || country END AS place
                       FROM plays WHERE player=t.player AND day=t.last_day
                   ))
            FROM totals t LEFT JOIN player_names n USING(player)
            ORDER BY t.duration DESC, t.player
        """, (since,)).fetchall()
        last = db.execute("SELECT coalesce(max(ts),0) FROM checkpoint").fetchone()[0]
        return dict(days=days, players=players, countries=countries, cities=cities, allowed=policy(),
                    sampling=0 <= now-last < 150, time=now)
