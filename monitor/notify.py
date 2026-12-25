"""Optional Telegram notifications. Messages carry no nicknames, IPs or Steam IDs."""
from collections import Counter, deque
import json
import logging
from pathlib import Path
from queue import Full, Queue
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API = "https://api.telegram.org"
# Waves of one attack closer than this make a single pair of messages.
QUIET = 120
# Nobody waits for an empty server, give Docker time to bring it back.
EMPTY_SILENCE = 300
# Lost connections are counted over a minute, collected a little longer
# before the message, and reported at most once in ten minutes.
LOST_WINDOW, LOST_DELAY, LOST_PAUSE = 60, 10, 600
# Give up on a message that could not be delivered for this long.
EXPIRE = 6 * 3600


def number(value, digits=0):
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def duration(seconds):
    minutes = round(seconds / 60)
    if seconds < 60:
        return f"{max(1, round(seconds))} с"
    return f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч {minutes % 60} мин"


def flag(country):
    """Emoji flag: two regional indicator letters."""
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in country) + " " + country if country.isalpha() else "неизвестно"


def shares(counts, total, limit):
    """The largest of {name: count} as "name 25%" and the share of the rest."""
    top = counts.most_common(limit)
    rest = total - sum(n for _, n in top)
    return ", ".join([f"{name} {number(100 * n / total)}%" for name, n in top]
                     + ([f"другие {number(100 * rest / total)}%"] if rest else []))


class Alerts:
    """Turn collected state into messages. One call of `send` per check at most."""
    def __init__(self, send, lost=3):
        if lost < 1:
            raise ValueError("ALERT_LOST must be positive")
        self.send, self.lost_limit = send, lost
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
        messages = [*self._attack(now, attack), *self._servers(now, servers), *self._lost(now, servers)]
        if messages:
            self.send("\n\n".join(messages))

    def _attack(self, now, attack):
        if attack:
            first = not self.waves
            # The detector goes on updating this very object until it ends.
            if first or self.waves[-1] is not attack:
                self.waves.append(attack)
            if first:
                yield (f"⚠️ Возможная DDoS-атака\nСейчас до {number(attack['peak_mbps'], 1)} Мбит/с и "
                       f"{number(attack['peak_pps'])} PPS"
                       + ("\nФильтр в режиме симуляции, трафик не блокируется" if attack["dry_run"] else ""))
        elif self.waves and now - self.waves[-1]["end"] >= QUIET:
            waves, self.waves = self.waves, []
            total = {key: sum(w[key] for w in waves) for key in ("packets", "dropped", "bans", "megabytes")}
            partial = any(w["partial"] for w in waves)
            least = "не менее " if partial else ""
            began, ended = waves[0]["start"], waves[-1]["end"]
            lines = ["Данные фильтра пропали во время атаки" if waves[-1].get("interrupted")
                     else "✅ Атака прекратилась",
                     f"Длительность {duration(ended - began)}" + (f", волн {len(waves)}" if len(waves) > 1 else "")
                     + "".join(time.strftime(f, time.gmtime(t)) for f, t in ((" (%H:%M", began), ("–%H:%M UTC)", ended))),
                     f"Пик {least}{number(max(w['peak_mbps'] for w in waves), 1)} Мбит/с и "
                     f"{number(max(w['peak_pps'] for w in waves))} PPS, "
                     f"в среднем {least}{number(total['megabytes'] * 8 / max(1, sum(w['end'] - w['start'] for w in waves)), 1)} Мбит/с, "
                     f"всего {least}{number(total['megabytes'])} МБ"]
            if not partial and total["packets"]:
                lines.append(f"Отброшено {number(100 * total['dropped'] / total['packets'], 1)}% пакетов, "
                             f"банов {total['bans']}")
            countries, cities = Counter(), Counter()
            for wave in waves:
                countries.update({flag(country): n for country, n in wave.get("countries", {}).items()})
                cities.update({city: n for _, city, n in wave.get("cities", ()) if city})
            if countries:
                sources = sum(countries.values())
                lines.append(f"Откуда: {shares(countries, sources, 5)}")
                if cities:
                    lines.append("Больше всего: " + ", ".join(f"{city} {n}" for city, n in cities.most_common(4)))
            yield "\n".join(lines)

    def _servers(self, now, servers):
        for server in servers:
            port, name = server["port"], server["name"]
            control = server.get("control") or {}
            if server["online"]:
                self.seen[port] = server["time"], len(server["players"])
                if port in self.down:
                    yield f"✅ {name} снова на связи, перерыв {duration(server['time'] - self.down.pop(port))}"
            elif control.get("stopped"):
                self.seen.pop(port, None)
            elif control.get("expected"):
                continue
            # Servers that were already silent when the monitor started are not news.
            elif port in self.seen and port not in self.down:
                stamp, players = self.seen[port]
                if players:
                    self.down[port] = stamp
                    yield f"🔴 {name} не отвечает. На сервере было людей: {players}"
                elif now - stamp >= EMPTY_SILENCE:
                    self.down[port] = stamp
                    yield f"🔴 {name} не отвечает уже {duration(now - stamp)}. Сервер был пуст"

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
            yield (f"⚠️ Игроки теряют связь: {sum(counts.values())} за минуту\n"
                   + ", ".join(f"{name} {n}" for name, n in counts.most_common())
                   + ("\nСовпало с возможной атакой" if self.waves else ""))


class Rejected(Exception):
    """Telegram refused the request, repeating it will not help."""


class Telegram:
    def __init__(self, token, chat=None, name=""):
        # Also keeps a malformed token out of the URL and of error messages.
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("telegram.json: wrong token format")
        if chat is not None and not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]+", str(chat)):
            raise ValueError("telegram.json: wrong chat_id format")
        self.token, self.chat, self.name = token, chat, str(name)
        self.queue = Queue(maxsize=100)
        self.error = None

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
        return cls(config.get("token"), config.get("chat_id"), config.get("name", ""))

    def call(self, method, **params):
        # The URL contains the token: never log it or an exception with it.
        request = Request(f"{API}/bot{self.token}/{method}", data=json.dumps(params).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response)["result"]
        except HTTPError as error:
            try:
                reply = json.load(error)
                text = str(reply.get("description"))[:200]
                delay = int(reply.get("parameters", {}).get("retry_after", 0))
            except (ValueError, AttributeError, TypeError, OSError):
                text, delay = f"HTTP {error.code}", 0
            if error.code == 429 or error.code >= 500:
                failure = OSError(text)
                failure.delay = min(delay, 3600)
                raise failure from None
            raise Rejected(text) from None

    def deliver(self, text):
        self.call("sendMessage", chat_id=self.chat, text=text[:4000],
                  link_preview_options={"is_disabled": True})

    def send(self, text):
        try:
            self.queue.put_nowait((time.time(), f"{self.name}: {text}" if self.name else text))
        except Full:
            logging.warning("Telegram queue is full, message dropped")

    def run(self, sleep=time.sleep):
        while True:
            self.process(*self.queue.get(), sleep)

    def process(self, created, text, sleep):
        """Repeat until delivered: during an attack the network may be down."""
        delay = 5
        while True:
            age = time.time() - created
            late = "" if age < 60 else f"\n(сообщение от {time.strftime('%d.%m %H:%M', time.gmtime(created))} UTC)"
            try:
                self.deliver(text + late)
                self.error = None
                return
            except Rejected as error:
                self.error = str(error)
                logging.warning("Telegram rejected a message: %s", error)
                return
            except Exception as error:
                reason = str(getattr(error, "reason", error)) or type(error).__name__
                if self.error != reason:
                    logging.warning("Telegram is unavailable: %s", reason)
                self.error = reason
                if age > EXPIRE:
                    logging.warning("Telegram message expired")
                    return
                sleep(max(delay, getattr(error, "delay", 0)))
                delay = min(delay * 2, 300)


def main(path):
    """Send a test message, or list the chats of the bot to find chat_id."""
    try:
        bot = Telegram.load(path)
        if bot is None:
            return f"Нет файла {path}"
        if bot.chat is None:
            chats = {}
            for update in bot.call("getUpdates"):
                chat = (update.get("message") or update.get("my_chat_member") or {}).get("chat")
                if chat:
                    chats[chat["id"]] = chat.get("title") or chat.get("username") or chat.get("first_name", "")
            for chat, title in chats.items():
                print(f"chat_id {chat}  {title}")
            return None if chats else "Чатов нет. Напишите боту /start и повторите команду"
        bot.deliver((f"{bot.name}: " if bot.name else "") + "Проверка уведомлений мониторинга")
    except (ValueError, Rejected, OSError) as error:
        return f"Ошибка: {getattr(error, 'reason', error)}"
    print("Сообщение отправлено")


if __name__ == "__main__":
    sys.exit(main(Path("/config/telegram.json")))
