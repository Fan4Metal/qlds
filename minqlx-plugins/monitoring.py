"""Local read-only telemetry for the optional monitoring Compose overlay."""
import json
import os
import time
from pathlib import Path

import minqlx


DIRECTORY = Path("/run/ql-players")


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
        if DIRECTORY.is_dir():
            self.port = int(os.environ["NET_PORT"])
            self.next_sample = self.next_error = 0
            self.add_hook("frame", self.sample)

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
            for player in self.players():
                steam = str(player.steam_id)
                if steam == "0" or steam.startswith("9"):
                    bots += 1
                    continue
                players.append(dict(name=player.clean_name, steam=steam, ip=player.ip,
                                    team=player.team, ping=player.ping))
            rx, tx = network()
            data = dict(time=time.time(), players=players, bots=bots,
                        map=self.get_cvar("mapname"), rx=rx, tx=tx)
            tmp = DIRECTORY / f"{self.port}.tmp"
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(DIRECTORY / f"{self.port}.json")
        except Exception:
            if now >= self.next_error:
                self.next_error = now + 60
                minqlx.get_logger(self).exception("Cannot publish player snapshot")
