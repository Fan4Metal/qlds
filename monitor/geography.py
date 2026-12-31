"""Daily pseudonymous aggregates. Only the monitor owns this SQLite file."""
from collections import Counter
import csv
import hashlib
import io
import ipaddress
import math
import re
import secrets
import sqlite3
import statistics
from pathlib import Path

DENIED = Path("/run/qlds-geoblock/denied")
RULES = Path("/config-geoblock/geoblock.conf")


def policy():
    """Allowed countries, if known, and whether denied addresses are sampled."""
    try:
        # Never execute config from the host.
        text = RULES.read_text()
    except OSError:
        return None, False
    match = re.search(r'^GEOBLOCK_COUNTRIES="([a-zA-Z\s]+)"', text, re.M)
    sample = re.search(r"""^GEOBLOCK_SAMPLE=["']?1\b""", text, re.M)
    return match[1].upper().split() if match else None, bool(sample)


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


def markers(places):
    """Map every (country, city, lat, lon) to one marker per actual city.

    A monthly GeoIP release may move the coordinates of a city. Nearby points
    with the same name share the first of them, so pass the latest ones first.
    Namesakes further apart remain separate cities.
    """
    known, result = {}, {}
    for cc, city, lat, lon in places:
        points = known.setdefault((cc, city), [])
        for a, b in points:
            # Degrees of latitude, 0.5 is about 55 km.
            if math.hypot(lat - a, (lon - b) * math.cos(math.radians(lat))) < 0.5:
                break
        else:
            a, b = lat, lon
            points.append((a, b))
        result[cc, city, lat, lon] = cc, city, a, b
    return result


# Small cohorts and identifiers stay out of the downloadable report.
MIN_PLAYERS = 5
# A longer pause, in seconds, starts a new session: a match and a map change are shorter.
BREAK = 600


def csv_label(value):
    # Prevent spreadsheet formula evaluation even with a custom location database.
    value = " ".join(value.split())
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


CSV_ENGLISH = {
    "Период, дней UTC": "Period, UTC days", "Разрез": "Breakdown", "Группа": "Group",
    "Уникальные игроки": "Unique players", "Человеко-часы": "Player hours", "Игроки с пингом": "Players with ping",
    "Средний пинг, мс": "Average ping, ms", "Медиана пинга, мс": "Median ping, ms", "P90 пинга, мс": "P90 ping, ms",
    "Все игроки": "All players", "Все локации": "All locations", "Страна": "Country", "Город": "City",
    "Время в игре": "Time played", "Средний пинг игрока": "Average ping of a player",
    "До 1 ч": "Up to 1 h", "1–5 ч": "1–5 h", "5–20 ч": "5–20 h", "От 20 ч": "From 20 h",
    "До 30 мс": "Up to 30 ms", "30–49 мс": "30–49 ms", "50–79 мс": "50–79 ms", "80–119 мс": "80–119 ms",
    "От 120 мс": "From 120 ms"}


def statistics_csv(db, now, days, retention, language="ru"):
    """Build only anonymous group summaries, independently of the admin UI data."""
    days = min(days or retention, retention)
    end = int(now // 86400)
    since = end - days + 1
    groups = {}

    def add(kind, label, player, hours, ping, measured):
        group = groups.setdefault((kind, label), {})
        totals = group.setdefault(player, [0, 0, 0])
        totals[0] += hours
        totals[1] += ping
        totals[2] += measured

    for player, code, city, seconds, ping, measured in db.execute("""
        SELECT player, country, city, sum(seconds), sum(ping), sum(measured)
        FROM plays WHERE day BETWEEN ? AND ? GROUP BY player, country, city
    """, (since, end)):
        values = player, seconds / 3600, ping, measured
        add("Все игроки", "Все локации", *values)
        add("Страна", code, *values)
        if city:
            add("Город", f"{city}, {code}", *values)

    for player, (hours, ping, measured) in groups.get(("Все игроки", "Все локации"), {}).items():
        band = "До 1 ч" if hours < 1 else "1–5 ч" if hours < 5 else "5–20 ч" if hours < 20 else "От 20 ч"
        add("Время в игре", band, player, hours, ping, measured)
        if measured:
            avg = ping / measured
            band = ("До 30 мс" if avg < 30 else "30–49 мс" if avg < 50 else
                    "50–79 мс" if avg < 80 else "80–119 мс" if avg < 120 else "От 120 мс")
            add("Средний пинг игрока", band, player, hours, ping, measured)

    out = io.StringIO(newline="")
    english = language == "en"
    def words(text):
        return CSV_ENGLISH.get(text, text) if english else text
    # Spreadsheets expect the separators of their language.
    writer = csv.writer(out, delimiter="," if english else ";")
    writer.writerow([words(title) for title in ["Период, дней UTC", "Разрез", "Группа", "Уникальные игроки",
                     "Человеко-часы", "Игроки с пингом", "Средний пинг, мс",
                     "Медиана пинга, мс", "P90 пинга, мс"]])
    for (kind, label), group in groups.items():
        if len(group) < MIN_PLAYERS:
            continue
        pings = sorted(p / m for _, p, m in group.values() if m)
        stats = [""] * 4
        if len(pings) >= MIN_PLAYERS:
            stats = [len(pings), round(statistics.mean(pings)), round(statistics.median(pings)),
                     round(pings[math.ceil(0.9 * len(pings)) - 1])]
        total = sum(v[0] for v in group.values())
        hours = f"{total:.1f}"
        writer.writerow([days, words(kind), csv_label(words(label)), len(group),
                         hours if english else hours.replace(".", ","), *stats])
    return out.getvalue().encode("utf-8-sig")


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
            CREATE TABLE IF NOT EXISTS sessions (
                player BLOB, start INTEGER, port INTEGER, end INTEGER,
                seconds REAL, ping REAL, measured REAL,
                PRIMARY KEY(player, start, port)
            ) WITHOUT ROWID;
        """)
        # Databases made before the panel kept Steam IDs. A row gets its ID
        # when the player comes back, until then the report shows the hash.
        if "steam" not in {c[1] for c in self.db.execute("PRAGMA table_info(player_names)")}:
            self.db.execute("ALTER TABLE player_names ADD COLUMN steam TEXT")
        key = self.db.execute("SELECT key FROM secret").fetchone()
        if not key:
            with self.db:
                self.db.execute("INSERT INTO secret VALUES (?)", (secrets.token_bytes(32),))
        self.key = self.db.execute("SELECT key FROM secret").fetchone()[0]
        self.last = self.db.execute("SELECT coalesce(max(ts),0) FROM checkpoint").fetchone()[0]
        self.seen = {}
        self.pending = {}
        self.names = {}
        # Latest session of a player on a server. A restarted panel goes on with it.
        self.sessions = {(player, port): [start, end, seconds, ping, measured]
                         for player, port, start, end, seconds, ping, measured in self.db.execute("""
            SELECT player, port, start, end, seconds, ping, measured FROM sessions
            WHERE end > (SELECT max(end) FROM sessions) - ? ORDER BY end
        """, (BREAK,))}
        self.changed = set()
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
                known, stamp, _ = self.names.get(player, ("", 0, None))
                if t > stamp:
                    self.names[player] = (name or known, t, p["steam"])
                key = (int(t // 86400), player, *lookup(p["ip"]))
                values = self.pending.setdefault(key, [0, 0, 0])
                values[0] += dt
                measured = dt if isinstance(p["ping"], (int, float)) and 0 < p["ping"] < 999 else 0
                ping = measured * p["ping"] if measured else 0
                values[1] += ping
                values[2] += measured
                if dt:
                    session = self.sessions.get((player, server["port"]))
                    if not session or not 0 <= t - session[1] <= BREAK:
                        session = self.sessions[player, server["port"]] = [int(prev), t, 0, 0, 0]
                    session[1] = t
                    for i, value in enumerate((dt, ping, measured), 2):
                        session[i] += value
                    self.changed.add((player, server["port"]))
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
                INSERT INTO player_names(player, name, seen, steam) VALUES (?,?,?,?)
                ON CONFLICT DO UPDATE SET name=coalesce(nullif(excluded.name,''), name),
                    seen=excluded.seen, steam=excluded.steam
                WHERE excluded.seen > seen
            """, [(player, *values) for player, values in self.names.items()])
            self.db.executemany("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?)",
                                [(player, start, port, int(end), *totals) for player, port in self.changed
                                 for start, end, *totals in [self.sessions[player, port]]])
            if ts != self.last:
                self.db.execute("DELETE FROM checkpoint")
                self.db.execute("INSERT INTO checkpoint VALUES (?)", (ts,))
                self.db.executemany("""
                    INSERT INTO denied VALUES (?,?,?)
                    ON CONFLICT DO UPDATE SET samples=samples+excluded.samples
                """, [(ts // 86400, code, n) for code, n in counts.items()])
            self.db.execute("DELETE FROM plays WHERE day < ?", (today - self.retention + 1,))
            self.db.execute("DELETE FROM denied WHERE day < ?", (today - self.retention + 1,))
            self.db.execute("DELETE FROM sessions WHERE end < ?", ((today - self.retention + 1) * 86400,))
            self.db.execute("DELETE FROM player_names WHERE seen < ?",
                            ((today - self.retention + 1) * 86400,))
        self.last = ts
        self.names.clear()
        self.pending.clear()
        self.changed.clear()
        self.sessions = {key: s for key, s in self.sessions.items() if now - s[1] <= BREAK}
        return True

    @staticmethod
    def card(db, account, now):
        """Everything kept about one player, found by Steam ID or by the short code."""
        found = db.execute("""
            SELECT player, name, steam, seen FROM player_names
            WHERE steam = ? OR (steam IS NULL AND substr(hex(player),1,12) = ?)
        """, (account, account)).fetchone()
        if not found:
            return None
        player, name, steam, seen = found
        days = db.execute("""
            SELECT day, sum(seconds), sum(ping)/sum(measured) FROM plays WHERE player = ? GROUP BY day ORDER BY day
        """, (player,)).fetchall()
        ping = db.execute("SELECT sum(ping)/sum(measured) FROM plays WHERE player = ?", (player,)).fetchone()[0]
        cities = db.execute("""
            SELECT city, country, count(DISTINCT day), sum(seconds), max(day) FROM plays
            WHERE player = ? GROUP BY city, country ORDER BY 4 DESC LIMIT 10
        """, (player,)).fetchall()
        servers = db.execute("""
            SELECT port, count(*), sum(seconds) FROM sessions WHERE player = ? GROUP BY port ORDER BY 3 DESC
        """, (player,)).fetchall()
        sessions = db.execute("""
            SELECT start, end, port, seconds, ping/nullif(measured,0) FROM sessions
            WHERE player = ? ORDER BY end DESC LIMIT 20
        """, (player,)).fetchall()
        return dict(name=name, steam=steam, seen=seen, seconds=sum(d[1] for d in days), days=len(days),
                    first=days[0][0] if days else None, ping=ping, daily=[d for d in days if d[0] > now // 86400 - 30],
                    cities=cities, servers=servers, sessions=sessions, time=now)

    @staticmethod
    def trends(db, now, days, retention):
        """Players and hours of every day, or of every week of a long period, and the sessions."""
        today = int(now // 86400)
        since = today - min(days or retention, retention) + 1
        first = db.execute("SELECT min(day) FROM plays").fetchone()[0]
        start = max(since, today if first is None else first)
        step = 7 if today - start >= 120 else 1
        # Everybody is new on the first day of the records, so nobody is counted as new then.
        # Weeks start on Monday, as 1970-01-05 did.
        daily = db.execute("""
            WITH firsts AS (SELECT player, min(day) AS debut FROM plays GROUP BY player)
            SELECT day - (day + 3) % ?, count(DISTINCT player),
                   count(DISTINCT CASE WHEN day = debut AND day > ? THEN player END),
                   sum(seconds), sum(ping)/sum(measured)
            FROM plays JOIN firsts USING(player) WHERE day >= ? GROUP BY 1 ORDER BY 1
        """, (step, first or 0, since)).fetchall()
        players = db.execute("""
            SELECT count(DISTINCT player), day FROM plays WHERE day >= ? GROUP BY day
        """, (since,)).fetchall()
        sessions = db.execute("""
            SELECT port, count(*), count(DISTINCT player), sum(seconds) FROM sessions
            WHERE end >= ? GROUP BY port ORDER BY 4 DESC
        """, (since * 86400,)).fetchall()
        return dict(first=first, start=start, today=today, step=step, daily=daily,
                    busiest=max(players, key=lambda p: p[0], default=None),
                    average=sum(n for n, _ in players) / (today - start + 1), sessions=sessions)

    @staticmethod
    def report(db, now, days, retention, rules=None):
        """`rules` are the allowed countries and the sampling, by default from geoblock.conf."""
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
        # Derive the marker and its roster from the same location-specific
        # records. A player's last known city may differ from earlier visits.
        # One query: the sampler may add a city between two of them.
        visits = db.execute("""
            SELECT country, city, lat, lon, max(day),
                   coalesce(n.steam, substr(hex(player),1,12)),
                   count(*), sum(seconds), sum(ping), sum(measured)
            FROM plays LEFT JOIN player_names n USING(player)
            WHERE day >= ? AND lat IS NOT NULL
            GROUP BY country, city, lat, lon, player
        """, (since,)).fetchall()
        marker = markers(v[:4] for v in sorted(visits, key=lambda v: (-v[4], v[2], v[3])))
        locations = {}
        for cc, city, lat, lon, _, pid, active, sec, ping, measured in visits:
            roster = locations.setdefault(marker[cc, city, lat, lon], {})
            # A day of one player in a city is a single row, so days add up.
            totals = roster.setdefault(pid, [0, 0, 0, 0])
            for i, value in enumerate((active, sec, ping, measured)):
                totals[i] += value
        cities, rosters = [], []
        for place, roster in sorted(locations.items(),
                                    key=lambda item: -sum(v[1] for v in item[1].values()))[:1000]:
            _, sec, ping, measured = map(sum, zip(*roster.values()))
            cities.append((*place, len(roster), sec, ping / measured if measured else None))
            rosters.append([(pid, active, sec, ping / measured if measured else None)
                            for pid, (active, sec, ping, measured) in
                            sorted(roster.items(), key=lambda item: -item[1][1])])
        # One account across all servers and locations. Keep the day count
        # independent of the number of cities visited on the same day.
        players = db.execute("""
            WITH totals AS (
                SELECT player, count(DISTINCT day) AS days, max(day) AS last_day,
                       sum(seconds) AS duration, sum(ping)/sum(measured) AS avg_ping
                FROM plays WHERE day >= ? GROUP BY player
            )
            SELECT coalesce(n.steam, substr(hex(t.player),1,12)), nullif(n.name,''),
                   t.days, t.duration,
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
        allowed, sampled = rules or policy()
        # sampling is None when the optional sample is off: nothing is missing.
        return dict(days=days, players=players, countries=countries, cities=cities,
                    rosters=rosters, allowed=allowed,
                    sampling=0 <= now-last < 150 if sampled else None, time=now)
