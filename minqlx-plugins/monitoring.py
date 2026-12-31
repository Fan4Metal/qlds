"""Local telemetry for the local monitoring dashboard. In return the dashboard tells about
an attack on the host and brings the messages of the administrator, for the chat of the game,
and the bans, for those who are playing."""
from collections import deque
import json
import os
import re
import time
from pathlib import Path

import minqlx


DIRECTORY = Path("/run/ql-players")
ATTACK_STARTED = "^3Сервер под DDoS-атакой. ^7Защита работает, возможны кратковременные лаги."
ATTACK_ENDED = "^2Атака закончилась. ^7Спасибо, что остались!"
# A message that comes later than this, in seconds, is not worth saying.
MESSAGE_AGE = 30
# The game cuts a line in the center of the screen after so many bytes, colors included.
# A Cyrillic letter takes two of them.
CENTER_BYTES = 50


def centered(text):
    """The text in lines that fit. A color ends with its line in the game, so it is repeated."""
    lines, line = [], ""

    def begin(rest):
        """The start of the next line, in the color in which this one ends."""
        colors = re.findall(r"\^[0-7]", line)
        return rest if not colors or re.match(r"\^[0-7]", rest) else colors[-1] + rest

    for word in text.split():
        longer = f"{line} {word}" if line else word
        if line and len(longer.encode()) > CENTER_BYTES:
            lines.append(line)
            longer = begin(word)
        line = longer
        # A word longer than the line, without cutting a letter or a color in two.
        while len(line.encode()) > CENTER_BYTES:
            rest, line = line, line.encode()[:CENTER_BYTES].decode(errors="ignore").removesuffix("^")
            lines.append(line)
            line = begin(rest[len(line):])
    return "\n".join([*lines, line])


def network():
    # The game runs in its own network namespace. Exclude loopback.
    rx = tx = 0
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        device, values = line.split(":")
        if device.strip() != "lo":
            fields = values.split()
            rx += int(fields[0])
            tx += int(fields[8])
    return rx, tx


class monitoring(minqlx.Plugin):
    def __init__(self):
        super().__init__()
        if os.getenv("MONITORING", "0") == "1" and DIRECTORY.is_dir():
            self.port = int(os.environ["NET_PORT"])
            self.next_sample = self.next_error = 0
            self.departures = deque(maxlen=64)
            # Steam IDs of those who know about the attack, None without one.
            self.told = None
            # The last message of the administrator. Those from before the start are old.
            self.heard = self.kicked = int(time.time() * 1000)
            # The scores are shown after a match, the game still calls it in progress.
            self.over = False
            self.add_hook("player_disconnect", self.disconnect)
            self.add_hook("game_end", self.finish)
            self.add_hook("map", self.begin)
            self.add_hook("game_start", self.begin)
            self.add_hook("frame", self.sample)

    def disconnect(self, player, reason):
        steam = str(player.steam_id)
        if steam == "0" or steam.startswith("9"):
            return
        text = (reason or "").lower()
        # Reasons can include arbitrary admin text. Only export a category.
        if "timed out" in text or "timeout" in text:
            category = "timeout"
        elif "kick" in text or "banned" in text:
            category = "kick"
        elif "connection lost" in text or "lost connection" in text:
            category = "lost"
        elif "disconnect" in text or "quit" in text:
            category = "quit"
        else:
            category = "unknown"
        self.departures.append(dict(id=time.time_ns(), time=time.time(),
                                    name=player.clean_name[:64], reason=category))

    def finish(self, *args):
        self.over = True

    def begin(self, *args):
        self.over = False

    def attack_notice(self, players):
        """Tell everyone once about an attack, those who join later too, and about its end."""
        try:
            state = json.loads((DIRECTORY / "attack.state").read_text(encoding="utf-8"))
            attack, flood = state["attack"], state["flood"]
            # The dashboard repeats this during an attack. If it stopped, the end is unknown.
            if attack and time.time() - state["time"] > 30:
                attack = None
        except (OSError, ValueError, KeyError, TypeError):
            attack = None
        if attack:
            if self.told is None:
                self.told = set()
            for player in players if flood else ():
                if player.steam_id not in self.told and player.connection_state == "active":
                    self.told.add(player.steam_id)
                    player.tell(ATTACK_STARTED)
        elif self.told is not None:
            told, self.told = self.told, None
            if attack is False and any(player.steam_id in told for player in players):
                self.msg(ATTACK_ENDED)

    def announce(self):
        """Say what the administrator wrote in the dashboard, each message once."""
        try:
            messages = json.loads((DIRECTORY / "message.state").read_text(encoding="utf-8"))
            messages = [(m["id"], m["text"], m["center"]) for m in messages
                        if m["id"] > self.heard and self.port in m["ports"]]
        except (OSError, ValueError, KeyError, TypeError):
            return
        for number, text, center in sorted(messages):
            if time.time() * 1000 - number <= MESSAGE_AGE * 1000:
                # A quote would end the text in the command for the clients.
                text = " ".join(text.replace('"', "'").split())
                self.msg(text)
                if center:
                    self.center_print(centered(text))
            self.heard = number

    def expel(self, players):
        """Kick those who have just been banned in the dashboard, the ban itself is in Redis."""
        try:
            bans = [(b["id"], str(b["steam"]), str(b["reason"])) for b in json.loads((DIRECTORY / "kick.state").read_text(encoding="utf-8"))
                    if b["id"] > self.kicked and self.port in b["ports"]]
        except (OSError, ValueError, KeyError, TypeError):
            return
        for number, steam, reason in sorted(bans):
            self.kicked = number
            for player in players if time.time() * 1000 - number <= MESSAGE_AGE * 1000 else ():
                if str(player.steam_id) == steam:
                    player.kick("has been banned" + (f": {reason}" if reason else "."))

    def sample(self):
        # Only read Player objects on the game thread. No network calls, DNS,
        # Redis or disk writes here. The shared mount is a small tmpfs.
        now = time.monotonic()
        if now < self.next_sample:
            return
        self.next_sample = now + 3
        try:
            players = []
            bots = 0
            present = self.players()
            self.attack_notice([p for p in present if str(p.steam_id) != "0" and not str(p.steam_id).startswith("9")])
            self.announce()
            self.expel(present)
            for player in present:
                steam = str(player.steam_id)
                if steam == "0" or steam.startswith("9"):
                    bots += 1
                    continue
                players.append(dict(name=player.clean_name, steam=steam, ip=player.ip,
                                    team=player.team, ping=player.ping))
            rx, tx = network()
            stamp = time.time()
            while self.departures and stamp - self.departures[0]["time"] > 60:
                self.departures.popleft()
            data = dict(time=stamp, players=players, bots=bots, process_cpu=time.process_time(),
                        disconnects=list(self.departures),
                        map=self.get_cvar("mapname"), rx=rx, tx=tx, heard=self.heard, kicks=True,
                        match=bool(self.game and self.game.state == "in_progress" and not self.over))
            tmp = DIRECTORY / f"{self.port}.tmp"
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(DIRECTORY / f"{self.port}.json")
        except Exception:
            if now >= self.next_error:
                self.next_error = now + 60
                minqlx.get_logger(self).exception("Cannot publish player snapshot")
