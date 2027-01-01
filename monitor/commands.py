"""Commands of the Telegram bot and its daily summary. The texts carry no nicknames, IPs or Steam IDs."""
from contextlib import suppress
from datetime import datetime, timedelta
from functools import partial
import json
import logging
import re
import time

from notify import QUIET, Rejected, clock, dropped, duration, explain, number, peak, place, rate, summary

COMMANDS = {
    "today": "Атаки за сегодня",
    "week": "Атаки за 7 дней",
    "last": "Последняя атака подробно",
    "status": "Что происходит сейчас",
}
# Commands sent while the panel was off for longer than this are not news any more.
LATE = 120
# A summary that could not be sent for this long is skipped.
MISSED = 6 * 3600
# Telegram cuts long messages, and nobody reads them.
ROWS = 30
WEEKDAYS = "пн", "вт", "ср", "чт", "пт", "сб", "вс"


def group(incidents):
    """Attacks as lists of their waves, oldest first, the same ones as in the notifications."""
    attacks = []
    for wave in sorted(incidents, key=lambda wave: wave["start"]):
        if attacks and wave["start"] - attacks[-1][-1]["end"] < QUIET:
            attacks[-1].append(wave)
        else:
            attacks.append([wave])
    return attacks


def length(waves):
    return waves[-1]["end"] - waves[0]["start"]


def midnight(now, zone, days=0):
    """The beginning of today or of a day before it."""
    day = datetime.fromtimestamp(now, zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=days)


def during(incidents, since, until=float("inf")):
    """The attacks of a period and a warning if the oldest ones are not kept any more."""
    lost = len(incidents) >= 100 and min(wave["start"] for wave in incidents) > since
    return ([waves for waves in group(incidents)
             if waves[-1]["end"] >= since and waves[0]["start"] < until],
            ["", "Панель хранит только последние 100 записей, более ранние атаки сюда не вошли"] if lost else [])


def totals(attacks):
    waves = [wave for attack in attacks for wave in attack]
    return [f"Атак: <b>{len(attacks)}</b>, всего {duration(sum(map(length, attacks)))}",
            f"Пик: {peak(waves)}", *dropped(waves)]


def table(head, *rows):
    """One line for rich() and aligned() in notify.py. Narrow enough for a phone."""
    return "<table>" + "".join("<tr>" + "".join(f"<{tag}>{cell}</{tag}>" for cell in row) + "</tr>"
                               for tag, row in [("th", head), *(("td", row) for row in rows)]) + "</table>"


def figures(attacks):
    """Cells of a table: how long the attacks lasted in minutes and the highest rate."""
    return (number(max(1, sum(map(length, attacks)) / 60)), number(max(w["peak_mbps"] for waves in attacks for w in waves)))


def listed(attacks, since, zone, gone=None):
    """A table of attacks, with the date of one that began before `since`. `gone` counts
    the players who left, see summary() in notify.py."""
    rows, shown = [], attacks[-ROWS:]
    left = [gone and gone(waves[0]["start"], waves[-1]["end"]) for waves in shown]
    # Without the journal there is nothing to put into the column.
    known = any(left)
    for waves, players in zip(shown, left):
        began = datetime.fromtimestamp(waves[0]["start"], zone)
        ended = datetime.fromtimestamp(waves[-1]["end"], zone)
        rows.append((began.strftime("%H:%M" if began >= since else "%d.%m %H:%M")
                     + ("–сейчас" if waves[-1].get("active") else f"–{ended:%H:%M}"), *figures([waves]),
                     *([str(players[0]) if players else "—"] if known else [])))
    earlier = [f"Раньше ещё {len(attacks) - ROWS}"] if len(attacks) > ROWS else []
    return [*earlier, table(("Время", "Мин", "Мбит/с", *(["Потери связи"] if known else [])), *rows)]


def today(now, zone, incidents, status, gone=None):
    since = midnight(now, zone)
    attacks, warning = during(incidents, since.timestamp())
    title = ["<b>Атаки за сегодня</b>", clock(zone, "%d.%m", now), ""]
    if not attacks:
        return "\n".join([*title, "✅ Атак не было"])
    return "\n".join([*title, *totals(attacks), "", *listed(attacks, since, zone, gone), *warning])


def week(now, zone, incidents, status):
    days = [midnight(now, zone, ago) for ago in range(6, -1, -1)]
    attacks, warning = during(incidents, days[0].timestamp())
    title = ["<b>Атаки за 7 дней</b>", f"{days[0]:%d.%m}–{clock(zone, '%d.%m', now)}", ""]
    if not attacks:
        return "\n".join([*title, "✅ Атак не было"])
    rows = []
    for day, following in zip(days, [*days[1:], None]):
        # One that began before the first day belongs to it.
        found = [waves for waves in attacks
                 if (day is days[0] or waves[0]["start"] >= day.timestamp())
                 and (following is None or waves[0]["start"] < following.timestamp())]
        rows.append((f"{WEEKDAYS[day.weekday()]} {day:%d.%m}", *((str(len(found)), *figures(found)) if found else ("—", "", ""))))
    return "\n".join([*title, *totals(attacks), "", table(("День", "Атак", "Мин", "Мбит/с"), *rows), *warning])


def last(now, zone, incidents, status, gone=None):
    if not incidents:
        return "Записанных атак нет"
    waves = group(incidents)[-1]
    lines = ["⚠️ <b>Атака продолжается</b>" if waves[-1].get("active") else "<b>Последняя атака</b>",
             *summary(waves, partial(clock, zone), gone, f"{datetime.fromtimestamp(waves[0]['start'], zone):%d.%m}, ")]
    if waves[-1].get("interrupted"):
        lines += ["", "Данные фильтра пропали во время атаки"]
    return "\n".join(lines)


def game(server, now):
    """The line about a game server, None for one that does not run on this host."""
    name, control, seen = server["name"], server.get("control") or {}, server.get("seen")
    if control.get("busy"):
        words = {"start": "запускается", "stop": "останавливается", "restart": "перезапускается"}
        return f"🟡 <b>{name}</b>: {words[control['busy']]}"
    if server["online"]:
        people = len(server["players"])
        watching = sum(player["team"] == "spectator" for player in server["players"])
        return f"🟢 <b>{name}</b>: " + (f"людей {people}" if people else "пусто") + (f", из них зрителей {watching}" if watching else "")
    if control.get("state") == "missing" or not control.get("state") and (seen is None or now - seen > 86400):
        return None
    if control.get("stopped"):
        return f"⚪ <b>{name}</b>: остановлен"
    if control.get("expected"):
        return f"🟡 <b>{name}</b>: запускается"
    return f"🔴 <b>{name}</b>: не отвечает" + (f" уже {duration(now - seen)}" if seen is not None else "")


def current(now, zone, incidents, status):
    if now - status["time"] > 10:
        return "⚠️ Панель не получает данные, причина есть в её журнале"
    waves = group(incidents)[-1] if incidents else None
    lines = ["<b>Состояние</b>", *([f"⚠️ Атака с {clock(zone, '%H:%M', waves[0]['start'])}", f"Пик: {peak(waves)}"]
                                    if waves and waves[-1].get("active") else ["✅ Атаки нет"]), ""]
    xdp = status["xdp"]
    if xdp:
        mbps, pps = (passed + (drop or 0) for passed, drop in zip(xdp["pass"], xdp["drop"] or (0, 0)))
        lines.append(f"Трафик: <b>{rate(mbps)} Мбит/с</b>, {number(pps)} PPS")
        if xdp["drop"] and pps:
            lines.append(f"Отброшено: {number(100 * xdp['drop'][1] / pps, 1)}% пакетов")
        if xdp["dry_run"]:
            lines.append("Фильтр в режиме симуляции, трафик не блокируется")
        if (xdp.get("paused_until") or 0) > now:
            lines.append(f"Фильтр на паузе до {clock(zone, '%H:%M', xdp['paused_until'])}, новые баны не ставятся")
    else:
        lines.append("Нет данных фильтра")
    return "\n".join([*lines, "", *(filter(None, (game(server, now) for server in status["servers"])))]).rstrip()


def digest(until, zone, incidents, online, troubles, gone=None):
    """The summary of the day that ended at this moment. `online` is the highest number of players
    with its time, `troubles` are lost connections and servers that fell silent, None if unknown,
    `gone` counts the players who left during an attack."""
    since = day_before(until, zone)
    attacks, warning = during(incidents, since.timestamp(), until)
    lines = ["📊 <b>Сводка за сутки</b>", clock(zone, "%d.%m %H:%M", since.timestamp(), until), ""]
    lines += [*totals(attacks), "", *listed(attacks, since, zone, gone), *warning, ""] if attacks else ["✅ Атак не было", ""]
    if online:
        lines.append(f"Больше всего игроков: <b>{online[0]}</b> в {datetime.fromtimestamp(online[1], zone):%H:%M}"
                     if online[0] else "Игроков не было")
    if troubles:
        lost, silent = troubles
        lines.append(f"Потерь связи: {lost}" if lost else "Потерь связи не было")
        if silent:
            lines.append(f"Серверы замолкали при игроках: {silent}")
    return "\n".join(lines).rstrip()


def day_before(moment, zone):
    return datetime.fromtimestamp(moment, zone) - timedelta(days=1)


class Schedule:
    """When to send the daily summary. The last time is kept in a file, so that a restart of the
    panel neither repeats nor skips it."""
    def __init__(self, path):
        self.path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.setting, self.sent = str(data["setting"]), float(data["sent"])
        except (OSError, ValueError, KeyError, TypeError):
            self.setting, self.sent = None, 0

    def keep(self, setting, now):
        self.setting, self.sent = setting, now
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(dict(setting=setting, sent=now)), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            logging.exception("Cannot save the time of the daily summary")

    def due(self, now, bot):
        """The end of the day to tell about, None if it is not the time."""
        setting = f"{bot.digest} {bot.zone}" if bot and bot.digest else ""
        if setting != (self.setting or ""):
            # Not at once: the first one comes at the next chosen time.
            self.keep(setting, now)
        if not setting:
            return None
        hour, minute = map(int, bot.digest.split(":"))
        moment = datetime.fromtimestamp(now, bot.zone).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment.timestamp() > now:
            moment -= timedelta(days=1)
        moment = moment.timestamp()
        if moment <= self.sent:
            return None
        self.keep(setting, now)
        return moment if now - moment < MISSED else None


def answer(name, now, zone, incidents, status, gone=None):
    """The text for a command. `incidents` and `status` are those of the monitor,
    `gone` counts the players who left, see summary() in notify.py."""
    if name not in COMMANDS:
        return "\n".join(["<b>Команды</b>", "", *(f"/{command} — {text}" for command, text in COMMANDS.items())])
    if not status:
        return "Панель только что запустилась, повторите через несколько секунд"
    return dict(today=partial(today, gone=gone), week=week, last=partial(last, gone=gone), status=current)[name](now, zone, incidents, status)


def requested(message, bot, me):
    """The command in a message, None if it is not for this bot or not from its chat and topic."""
    chat = message.get("chat")
    if not chat or time.time() - message.get("date", 0) > LATE:
        return None
    # The file on the host may have the public name of the chat instead of the number.
    if str(bot.chat).lower() not in (str(chat["id"]), f"@{chat.get('username')}".lower()) or place(message)[1] != bot.topic:
        return None
    # "/start code" connects a bot, the panel has answered it already.
    text = re.fullmatch(r"/([a-z]+)(?:@(\w+))?", str(message.get("text", "")).strip().lower())
    if not text or text[2] and text[2] != me.lower() or text[1] not in (*COMMANDS, "start", "help"):
        return None
    return text[1]


def listen(bot, paused, answer):
    """Answer commands until the bot is closed. Telegram gives them to one listener only, so
    this waits while `paused`, when the panel itself expects a code from a new bot."""
    params = dict(allowed_updates=["message", "channel_post"])
    me, menu, delay = "", False, 5
    while not bot.closed.is_set():
        if not bot.commands or paused():
            bot.trouble = None
            bot.hang_up()
            if menu and not bot.commands:
                menu = False
                with suppress(Exception):
                    bot.call("deleteMyCommands", scope=dict(type="chat", chat_id=bot.chat))
            bot.closed.wait(1)
            continue
        try:
            me = me or str(bot.call("getMe")["username"])
            if not menu:
                # Channels have no menu, the commands work without it.
                with suppress(Rejected):
                    bot.call("setMyCommands", scope=dict(type="chat", chat_id=bot.chat),
                             commands=[dict(command=name, description=text) for name, text in COMMANDS.items()])
                menu = True
            updates = bot.poll(**params)
            bot.trouble, delay = None, 5
        except Exception as error:
            reason = explain(error)
            if bot.trouble != reason:
                logging.warning("Commands of the bot do not work: %s", reason)
            bot.trouble = reason
            bot.closed.wait(max(delay, getattr(error, "delay", 0)))
            delay = min(delay * 2, 60)
            continue
        for update in updates:
            params["offset"] = update["update_id"] + 1
            try:
                name = requested(update.get("message") or update.get("channel_post") or {}, bot, me)
                # Many commands at once must not hold up a message about an attack.
                # They may have been switched off during the long wait.
                if name and bot.commands and bot.queue.qsize() < 5:
                    bot.send(answer(name, bot.zone))
            except Exception:
                logging.exception("Cannot answer a command")
    bot.hang_up()
