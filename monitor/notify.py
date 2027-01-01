"""Optional Telegram notifications. Messages carry no nicknames, IPs or Steam IDs.

The texts are HTML of Telegram: what comes from outside goes through escape(). Only tables
differ, see table() in commands.py: they are made ready for sending here."""
from collections import Counter, deque
from contextlib import suppress
from datetime import datetime, timezone
from functools import partial
from html import escape, unescape
from http.client import HTTPSConnection
import json
import logging
import os
from pathlib import Path
from queue import Full, Queue
import re
import secrets
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

API = "https://api.telegram.org"
# Waves of one attack closer than this make a single pair of messages.
QUIET = 120
# As long as the plugin takes a message to the players, in seconds.
MESSAGE_AGE = 30
# Nobody waits for an empty server, give Docker time to bring it back.
EMPTY_SILENCE = 300
# Lost connections are counted over a minute, collected a little longer
# before the message, and reported at most once in ten minutes.
LOST_WINDOW, LOST_DELAY, LOST_PAUSE = 60, 10, 600
# Give up on a message that could not be delivered for this long.
EXPIRE = 6 * 3600
# How long Telegram holds a request for commands when there are none, the most it allows.
POLL = 50
# How long a new bot waits for the chat to be chosen.
LINK = 900
# What the panel changes in a connected bot.
SETTINGS = {"name", "timezone", "commands", "digest"}


def number(value, digits=0):
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def rate(mbps):
    """Without digits that tell nothing."""
    return number(mbps, 0 if mbps >= 100 else 1 if mbps >= 1 else 2)


def volume(megabytes):
    return f"{number(megabytes / 1000, 1)} ГБ" if megabytes >= 1000 else f"{number(megabytes)} МБ"


def plain(text):
    return unescape(re.sub(r"</?[a-z]+>", "", text))


def rich(text):
    """The text as HTML of a rich message, the only kind that can have tables."""
    # Every second part is a table.
    parts = re.split(r"(<table>.*?</table>)", text)
    for i, part in enumerate(parts):
        if i % 2:
            # Numbers are in all columns but the first.
            parts[i] = re.sub(r"(?<=</t[hd]>)<(t[hd])>", r'<\1 align="right">', part.replace("<table>", "<table bordered striped>"))
        else:
            parts[i] = "".join(f"<p>{paragraph.replace(chr(10), '<br>')}</p>" for paragraph in part.strip().split("\n\n") if paragraph)
    return "".join(parts)


def aligned(text):
    """The text for an ordinary message: tables become columns of a monospaced font."""
    def columns(table):
        rows = [re.findall(r"<t[hd]>(.*?)</t[hd]>", row) for row in re.findall(r"<tr>(.*?)</tr>", table[0])]
        widths = [max(map(len, column)) for column in zip(*rows)]
        return "<pre>" + "\n".join("  ".join([row[0].ljust(widths[0]), *(cell.rjust(width) for cell, width in zip(row[1:], widths[1:]))])
                                   .rstrip() for row in rows) + "</pre>"
    return re.sub(r"<table>.*?</table>", columns, text)


def duration(seconds):
    minutes = round(seconds / 60)
    if seconds < 60:
        return f"{max(1, round(seconds))} с"
    return f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч {minutes % 60} мин"


def find_zone(name):
    """The time zone with this IANA name, such as Europe/Moscow."""
    try:
        return timezone.utc if name == "UTC" else ZoneInfo(name)
    # Names are looked up as files, a folder or a wrong path gives other errors.
    except (KeyError, ValueError, TypeError, OSError):
        raise ValueError("telegram.json: unknown timezone") from None


def clock(zone, form, *moments):
    """The time in a zone with its offset from UTC, two moments make a range: 15:14–15:24 UTC+3."""
    times = [datetime.fromtimestamp(moment, zone) for moment in moments]
    offset = round(times[-1].utcoffset().total_seconds() / 60)
    hours, minutes = divmod(abs(offset), 60)
    shift = f"{'-' if offset < 0 else '+'}{hours}" + (f":{minutes:02}" if minutes else "") if offset else ""
    return "–".join(t.strftime(form) for t in times) + " UTC" + shift


def flag(country):
    """Emoji flag: two regional indicator letters."""
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in country) + " " + country if country.isalpha() else "неизвестно"


def shares(counts, total, limit):
    """The largest of {name: count} as "name 25%" and the share of the rest."""
    top = counts.most_common(limit)
    rest = total - sum(n for _, n in top)
    return ", ".join([f"{name} {number(100 * n / total)}%" for name, n in top]
                     + ([f"другие {number(100 * rest / total)}%"] if rest else []))


def peak(waves):
    return (f"<b>{rate(max(w['peak_mbps'] for w in waves))} Мбит/с</b>, "
            f"{number(max(w['peak_pps'] for w in waves))} PPS")


def dropped(waves):
    """The lines about the work of the filter, none if it did not count the packets all the time."""
    packets = sum(w["packets"] for w in waves)
    if any(w["partial"] for w in waves) or not packets:
        return []
    return [f"Отброшено: <b>{number(100 * sum(w['dropped'] for w in waves) / packets, 1)}%</b> пакетов",
            f"Банов: {number(sum(w['bans'] for w in waves))}"]


def crowd(servers):
    """The line about the people on the servers now, none if no server is known to work."""
    online = [server for server in servers if server["online"]]
    people = Counter({server["name"]: len(server["players"]) for server in online if server["players"]})
    if not people:
        return ["Игроков на серверах нет"] if online else []
    return [f"Игроков сейчас: <b>{sum(people.values())}</b> ("
            + ", ".join(f"{name} {n}" for name, n in people.most_common()) + ")"]


def summary(waves, show, gone=None, date=""):
    """Lines about one attack. `show` formats moments like clock(), `gone` tells how many
    players lost the connection and how many quit between two moments, None if unknown."""
    least = "не менее " if any(w["partial"] for w in waves) else ""
    began, ended, megabytes = waves[0]["start"], waves[-1]["end"], sum(w["megabytes"] for w in waves)
    lines = [f"{date}{show('%H:%M', began, ended)}, {duration(ended - began)}"
             + (f", волн {len(waves)}" if len(waves) > 1 else ""), "",
             f"Пик: {least}{peak(waves)}",
             f"В среднем: {least}{rate(megabytes * 8 / max(1, sum(w['end'] - w['start'] for w in waves)))} Мбит/с",
             f"Объём: {least}{volume(megabytes)}", *dropped(waves)]
    players = gone and gone(began, ended)
    if players:
        lines += ["", f"Потеряли связь: <b>{players[0]}</b>", f"Вышли сами: <b>{players[1]}</b>"]
    countries, cities = Counter(), Counter()
    for wave in waves:
        countries.update({flag(country): n for country, n in wave.get("countries", {}).items()})
        cities.update({city: n for _, city, n in wave.get("cities", ()) if city})
    if countries:
        lines += ["", f"Откуда: {escape(shares(countries, sum(countries.values()), 5), quote=False)}"]
        if cities:
            lines.append("Больше всего: " + ", ".join(f"{escape(city, quote=False)} {n}" for city, n in cities.most_common(4)))
    return lines


class GameNotice:
    """Tells the game servers about an attack through the folder of their snapshots. The
    plugin there writes to the chat. `attack` in the file is true until QUIET seconds after
    the last wave, then false, or null if the end was not seen. `flood` is true in a wave."""
    def __init__(self, path):
        self.path = path
        self.attack = None
        self.flood = False
        self.written = 0
        self.failed = False

    def check(self, now, detector):
        event, attack = detector.current, self.attack
        flood = bool(event and event["confirmed"])
        if attack:
            # Waves with short breaks are one attack for the players too.
            if not flood and now - detector.events[0]["end"] >= QUIET:
                attack = None if detector.events[0]["interrupted"] else False
        # The players are told that the protection works. A download by the administrator
        # is as large as an attack, but the filter does not drop most of it.
        elif flood and event["dropped"] > event["packets"] / 2:
            attack = True
        # Repeated during an attack: the plugin does not trust the word of a panel that stopped.
        flood = bool(attack and flood)
        if (attack, flood) == (self.attack, self.flood) and not (attack and now - self.written >= 5):
            return
        self.attack, self.flood, self.written = attack, flood, now
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(dict(time=now, attack=attack, flood=flood)), encoding="utf-8")
            tmp.replace(self.path)
            self.failed = False
        except OSError:
            if not self.failed:
                logging.exception("Cannot tell the game servers about an attack")
            self.failed = True


class Messages:
    """Passes what the administrator writes to the chat of the games, through the same folder.
    The plugin there takes every message with a larger id than the last one it said."""
    def __init__(self, path):
        self.path = path
        self.recent = []

    def send(self, now, text, center, ports):
        # Several of them may wait: the plugin looks every 3 seconds.
        recent = [m for m in self.recent if 0 <= now * 1000 - m["id"] < MESSAGE_AGE * 1000]
        number = max([int(now * 1000), *(m["id"] + 1 for m in recent)])
        recent.append(dict(id=number, text=text, center=center, ports=ports))
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(recent), encoding="utf-8")
        tmp.replace(self.path)
        self.recent = recent
        return dict(recent[-1], time=now)


class Kicks:
    """Tells the plugin whom to kick after a ban in the panel: minqlx itself looks at the bans only
    when somebody connects."""
    def __init__(self, path):
        self.path = path
        self.last = None

    def check(self, now, actions):
        """`actions` are those that the control service has finished lately."""
        bans = [dict(id=a["id"] // 10**6, steam=a["steam"], ports=a["ports"], reason=a["details"][1]) for a in actions
                if a["action"] == "ban" and 0 <= now - a["end"] < MESSAGE_AGE]
        number = max((ban["id"] for ban in bans), default=None)
        if number is None or number == self.last:
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(bans), encoding="utf-8")
            tmp.replace(self.path)
            self.last = number
        except OSError:
            logging.exception("Cannot tell the game servers about a ban")


class Alerts:
    """Turn collected state into messages. One call of `send` per check at most."""
    def __init__(self, send, lost=3, show=partial(clock, timezone.utc), gone=None):
        """`show` formats moments like clock(), in the time zone of the messages.
        `gone` counts the players who left, see summary()."""
        if lost < 1:
            raise ValueError("ALERT_LOST must be positive")
        self.send, self.lost_limit, self.show, self.gone = send, lost, show, gone
        self.waves = []
        self.seen = {}
        self.down = {}
        self.lost = {}
        self.lost_due = None
        self.lost_retry = 0
        self.started = None

    def check(self, now, attack, servers):
        """`attack` is the current confirmed event of the detector or None."""
        if self.started is None:
            self.started = now
        messages = [*self._attack(now, attack, servers), *self._servers(now, servers), *self._lost(now, servers)]
        if messages:
            self.send("\n\n".join(messages))

    def _attack(self, now, attack, servers):
        if attack:
            first = not self.waves
            # The detector goes on updating this very object until it ends.
            if first or self.waves[-1] is not attack:
                self.waves.append(attack)
            if first:
                yield "\n".join(["⚠️ <b>DDoS-атака</b>", f"Сейчас до {peak([attack])}", *crowd(servers),
                                 *(["Фильтр в режиме симуляции, трафик не блокируется"] if attack["dry_run"] else [])])
        elif self.waves and now - self.waves[-1]["end"] >= QUIET:
            waves, self.waves = self.waves, []
            title = "Данные фильтра пропали во время атаки" if waves[-1].get("interrupted") else "✅ <b>Атака прекратилась</b>"
            yield "\n".join([title, *summary(waves, self.show, self.gone)])

    def _servers(self, now, servers):
        for server in servers:
            port, name = server["port"], server["name"]
            control = server.get("control") or {}
            if server["online"]:
                self.seen[port] = server["time"], len(server["players"])
                if port in self.down:
                    yield f"✅ <b>{name}</b> снова на связи, перерыв {duration(server['time'] - self.down.pop(port))}"
            elif control.get("stopped"):
                self.seen.pop(port, None)
            elif control.get("expected"):
                continue
            # Servers that were already silent when the monitor started are not news.
            elif port in self.seen and port not in self.down:
                stamp, players = self.seen[port]
                if players:
                    self.down[port] = stamp
                    yield f"🔴 <b>{name}</b> не отвечает. На сервере было людей: {players}"
                elif now - stamp >= EMPTY_SILENCE:
                    self.down[port] = stamp
                    yield f"🔴 <b>{name}</b> не отвечает уже {duration(now - stamp)}. Сервер был пуст"

    def _lost(self, now, servers):
        for server in servers:
            for event in server.get("disconnects", ()):
                # Snapshots repeat an event for a minute, keep it once.
                if event["reason"] in ("timeout", "lost") and event["time"] >= self.started:
                    self.lost[server["port"], event["id"]] = event["time"], server["name"]
        self.lost = {key: value for key, value in self.lost.items()
                     if now - value[0] <= LOST_WINDOW + LOST_DELAY}
        if self.lost_due is None:
            recent = sum(now - stamp <= LOST_WINDOW for stamp, _ in self.lost.values())
            if recent >= self.lost_limit and now >= self.lost_retry:
                self.lost_due = now + LOST_DELAY
        elif now >= self.lost_due:
            self.lost_due, self.lost_retry = None, now + LOST_PAUSE
            counts = Counter(name for _, name in self.lost.values())
            yield (f"⚠️ <b>Игроки теряют связь</b>: {sum(counts.values())} за минуту\n"
                   + ", ".join(f"{name} {n}" for name, n in counts.most_common())
                   + ("\nСовпало с атакой" if self.waves else ""))


class Rejected(Exception):
    """Telegram refused the request, repeating it will not help."""


def explain(error):
    return str(getattr(error, "reason", error)) or type(error).__name__


def failure(code, body):
    """The exception for an answer of Telegram with this HTTP code."""
    try:
        reply = json.loads(body)
        text = str(reply.get("description"))[:200]
        delay = int(reply.get("parameters", {}).get("retry_after", 0))
    except (ValueError, AttributeError, TypeError):
        text, delay = f"HTTP {code}", 0
    if code != 429 and code < 500:
        return Rejected(text)
    error = OSError(text)
    error.delay = min(delay, 3600)
    return error


class Telegram:
    def __init__(self, token, chat=None, name="", username="", title="", topic=None, zone="UTC",
                 commands=True, digest=""):
        # Also keeps a malformed token out of the URL and of error messages.
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("telegram.json: wrong token format")
        if chat is not None and not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]+", str(chat)):
            raise ValueError("telegram.json: wrong chat_id format")
        if topic is not None and (type(topic) is not int or topic < 1):
            raise ValueError("telegram.json: wrong message_thread_id format")
        # The topic of a group with topics, None writes to the general one.
        self.token, self.chat, self.topic, self.name = token, chat, topic, str(name)
        # Of the bot and of the chat, known when it was connected from the panel.
        self.username, self.title = str(username), str(title)
        self.adjust(zone, commands, digest)
        # The connection for commands, see poll().
        self.line = None
        # Why the commands do not work now.
        self.trouble = None
        self.queue = Queue(maxsize=100)
        self.error = None
        self.attempts = 0
        self.closed = threading.Event()

    def adjust(self, zone, commands, digest):
        """The time zone, whether to answer commands, and the time of the daily summary or ""."""
        if type(commands) is not bool:
            raise ValueError("telegram.json: commands must be true or false")
        if not isinstance(digest, str) or not re.fullmatch(r"(([01][0-9]|2[0-3]):[0-5][0-9])?", digest):
            raise ValueError("telegram.json: digest must be a time like 09:00")
        self.zone, self.commands, self.digest = find_zone(zone), commands, digest

    @classmethod
    def load(cls, path):
        """None without the file, ValueError if it cannot be used."""
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise ValueError(f"telegram.json: {type(error).__name__}") from None
        if not isinstance(config, dict):
            raise ValueError("telegram.json: expected an object")
        return cls(config.get("token"), config.get("chat_id"), config.get("name", ""),
                   config.get("bot", ""), config.get("chat", ""), config.get("message_thread_id"),
                   config.get("timezone", "UTC"), config.get("commands", True),
                   config.get("digest", ""))

    def save(self, path):
        tmp = path.with_suffix(".tmp")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            json.dump(dict(token=self.token, chat_id=self.chat, message_thread_id=self.topic, name=self.name,
                           bot=self.username, chat=self.title, timezone=str(self.zone),
                           commands=self.commands, digest=self.digest), file)
        tmp.replace(path)

    def call(self, method, **params):
        # The URL contains the token: never log it or an exception with it.
        request = Request(f"{API}/bot{self.token}/{method}", data=json.dumps(params).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response)["result"]
        except HTTPError as error:
            try:
                body = error.read()
            except OSError:
                body = b""
            raise failure(error.code, body) from None

    def hang_up(self):
        if self.line:
            self.line.close()
            self.line = None

    def poll(self, **params):
        """Wait for commands. The connection stays open: making one takes kilobytes, and one
        for every request was seen as regular peaks on the traffic chart."""
        used = bool(self.line)
        try:
            if not self.line:
                self.line = HTTPSConnection(urlsplit(API).netloc, timeout=POLL + 15)
            self.line.request("POST", f"/bot{self.token}/getUpdates", json.dumps(dict(params, timeout=POLL)),
                              {"Content-Type": "application/json"})
            with self.line.getresponse() as response:
                code, body = response.status, response.read()
        except Exception as error:
            self.hang_up()
            # Telegram may close it at any time, that is no failure yet.
            if used and isinstance(error, ConnectionError):
                return self.poll(**params)
            raise
        if code != 200:
            raise failure(code, body)
        return json.loads(body)["result"]

    def show(self, form, *moments):
        return clock(self.zone, form, *moments)

    def signed(self, text):
        return f"<b>{escape(self.name, quote=False)}</b> · {text}" if self.name else text

    def deliver(self, text):
        params = dict(chat_id=self.chat)
        if self.topic is not None:
            params["message_thread_id"] = self.topic
        if "<table>" in text:
            try:
                return self.call("sendRichMessage", rich_message=dict(html=rich(text), skip_entity_detection=True), **params)
            except Rejected as error:
                # If the reason is not the table, the ordinary message is refused too.
                logging.warning("Telegram cannot show a table: %s", error)
            text = aligned(text)
        params["link_preview_options"] = {"is_disabled": True}
        # Cutting a long text could break its tags.
        if len(text) <= 4000:
            try:
                return self.call("sendMessage", text=text, parse_mode="HTML", **params)
            except Rejected as error:
                # The news matters more than its look.
                if "parse entities" not in str(error):
                    raise
                logging.warning("Telegram cannot read a text: %s", error)
        return self.call("sendMessage", text=plain(text)[:4000], **params)

    def send(self, text):
        try:
            self.queue.put_nowait((time.time(), self.signed(text)))
        except Full:
            logging.warning("Telegram queue is full, message dropped")

    def run(self):
        while not self.closed.is_set():
            message = self.queue.get()
            if message:
                self.process(*message, self.closed.wait)

    def close(self):
        """Drop what is not delivered yet and stop."""
        self.closed.set()
        with suppress(Full):
            self.queue.put_nowait(None)

    def process(self, created, text, sleep):
        """Repeat until delivered: during an attack the network may be down."""
        delay = 5
        while not self.closed.is_set():
            age = time.time() - created
            late = "" if age < 60 else f"\n\n<i>Сообщение от {self.show('%d.%m %H:%M', created)}</i>"
            try:
                self.deliver(text + late)
                self.error = None
                self.attempts += 1
                return
            except Rejected as error:
                self.error = str(error)
                self.attempts += 1
                logging.warning("Telegram rejected a message: %s", error)
                return
            except Exception as error:
                reason = explain(error)
                if self.error != reason:
                    logging.warning("Telegram is unavailable: %s", reason)
                self.error = reason
                self.attempts += 1
                if age > EXPIRE:
                    logging.warning("Telegram message expired")
                    return
                sleep(max(delay, getattr(error, "delay", 0)))
                delay = min(delay * 2, 300)


def place(message):
    """Chat, topic and title of the place a message was sent to."""
    chat = message["chat"]
    title = str(chat.get("title") or chat.get("username") or chat.get("first_name") or chat["id"])
    # Replies in groups without topics have a thread too, but cannot be written to by it.
    if not message.get("is_topic_message"):
        return chat["id"], None, title
    topic = message["message_thread_id"]
    # A message in a topic refers to the one that created it, the only source of the name.
    created = (message.get("reply_to_message") or {}).get("forum_topic_created") or {}
    return chat["id"], topic, f"{title} / {created.get('name') or topic}"


class Connection:
    """The bot in use and connecting another one from the panel.

    A file made on the host comes first, the panel only shows it. The chat of a new bot is
    the one that sends it a code known to the panel alone: anyone can write to a bot."""
    def __init__(self, host, own, changed, listen=None):
        """`listen` answers the commands sent to a bot, see commands.py."""
        self.own, self.changed, self.listen = own, changed, listen
        self.fixed = host.exists()
        self.lock = threading.Lock()
        self.bot = self.error = self.pending = self.failure = None
        try:
            bot = Telegram.load(host if self.fixed else own)
        except ValueError as error:
            # A typo in an optional feature must not take the dashboard down.
            self.error = str(error)
            logging.error("Notifications are off: %s", error)
            bot = None
        self.use(bot)

    def use(self, bot):
        if self.bot:
            self.bot.close()
        self.bot = bot
        if bot:
            self.error = None
            threading.Thread(target=bot.run, daemon=True).start()
            if self.listen:
                threading.Thread(target=self.listen, args=(bot, lambda: self.pending), daemon=True).start()
        self.changed(bot, self.error)

    def state(self):
        """What the panel shows. The token never leaves the server again."""
        with self.lock:
            bot, new = self.bot, self.pending
            return dict(fixed=self.fixed, connected=bool(bot), bot=bot and bot.username, chat=bot and bot.title,
                        name=bot.name if bot else "", timezone=str(bot.zone) if bot else "UTC",
                        commands=bot.commands if bot else True, trouble=bot.trouble if bot else None,
                        digest=bot.digest if bot else "",
                        error=bot.error if bot else self.error, attempts=bot.attempts if bot else 0, failure=self.failure,
                        pending=new and dict(bot=new["bot"].username, code=new["code"], error=new["error"],
                                             left=max(0, new["until"] - time.time())))

    def ask(self, body):
        """A request of the panel: a new bot, its settings, a test message, giving up or turning off."""
        try:
            request = json.loads(body)
        except RecursionError:
            raise ValueError("Too deep") from None
        if not isinstance(request, dict) or not all(type(value) in (str, bool) for value in request.values()):
            raise ValueError("Not a request")
        name = " ".join(str(request.get("name", "")).split())[:40]
        action = request.keys()
        with self.lock:
            if action == {"test"} and self.bot:
                self.bot.send("Проверка уведомлений мониторинга")
            elif self.fixed:
                return False
            elif action == {"token", *SETTINGS}:
                self.failure = None
                self.pending = dict(bot=Telegram(request["token"], name=name, zone=request["timezone"],
                                                 commands=request["commands"], digest=request["digest"]),
                                    code=secrets.token_hex(4), until=time.time() + LINK, error=None)
                threading.Thread(target=self.link, args=(self.pending,), daemon=True).start()
            elif action == {"cancel"}:
                self.pending = self.failure = None
            elif action == SETTINGS and self.bot:
                bot = self.bot
                before = bot.name, bot.zone, bot.commands, bot.digest
                bot.adjust(request["timezone"], request["commands"], request["digest"])
                bot.name = name
                try:
                    bot.save(self.own)
                except OSError:
                    bot.name, bot.zone, bot.commands, bot.digest = before
                    raise
            elif action == {"remove"}:
                self.own.unlink(missing_ok=True)
                self.error = None
                self.use(None)
            else:
                return False
        return True

    def finish(self, new, failure=None):
        with self.lock:
            if self.pending is new:
                self.pending, self.failure = None, failure

    def link(self, new):
        """Check the token, then wait for the code. Asks Telegram outside of the lock."""
        bot, params = new["bot"], dict(timeout=10, allowed_updates=["message", "channel_post"])
        while self.pending is new:
            if time.time() >= new["until"]:
                return self.finish(new, "expired")
            try:
                if not bot.username:
                    bot.username = str(bot.call("getMe")["username"])
                updates = bot.call("getUpdates", **params)
                new["error"] = None
            except Exception as error:
                if isinstance(error, Rejected) and not bot.username:
                    return self.finish(new, explain(error))
                new["error"] = explain(error)
                bot.closed.wait(5)
                continue
            for update in updates:
                params["offset"] = update["update_id"] + 1
                message = update.get("message") or update.get("channel_post") or {}
                if re.fullmatch(rf"/start(@\w+)?\s+{new['code']}", str(message.get("text", "")).strip()):
                    return self.connect(new, message)

    def connect(self, new, message):
        bot = new["bot"]
        bot.chat, bot.topic, bot.title = place(message)
        with self.lock:
            if self.pending is not new:
                return
            self.pending = None
            try:
                bot.save(self.own)
            except OSError as error:
                logging.exception("Cannot save the bot")
                self.failure = explain(error)
                return
            self.use(bot)
        bot.send("✅ Уведомления мониторинга подключены")


def main(path):
    """Send a test message, or list the chats of the bot to find chat_id."""
    try:
        bot = Telegram.load(path)
        if bot is None:
            return f"Нет файла {path}"
        if bot.chat is None:
            chats = {}
            for update in bot.call("getUpdates"):
                message = update.get("message") or update.get("my_chat_member") or {}
                if message.get("chat"):
                    chat, topic, title = place(message)
                    chats[chat, topic] = title
            for (chat, topic), title in chats.items():
                print(f"chat_id {chat}  " + (f"message_thread_id {topic}  " if topic else "") + title)
            return None if chats else "Чатов нет. Напишите боту /start и повторите команду"
        bot.deliver(bot.signed("Проверка уведомлений мониторинга"))
    except (ValueError, Rejected, OSError) as error:
        return f"Ошибка: {getattr(error, 'reason', error)}"
    print("Сообщение отправлено")


if __name__ == "__main__":
    HOST, OWN = Path("/config/telegram.json"), Path("/data/telegram.json")
    sys.exit(main(OWN if OWN.exists() and not HOST.exists() else HOST))
