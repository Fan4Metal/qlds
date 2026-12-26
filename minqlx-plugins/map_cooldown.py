"""
This is a plugin for minqlx created by Metal Fan (fan4_metal@mail.ru)
Copyright (c) 2026 Metal Fan

Version 0.1

Rejects "callvote map" for maps that were played recently, so that the same few
maps are not voted for over and over. A map rests until a number of other
matches have been played to the end; matches that were aborted do not count.
The end-of-match vote, "callvote nextmap" and the admin command !map are not
limited.

Commands:
    !recent - lists the maps that are resting now

Cvars:
    qlx_mapCooldownMatches - how many matches a map rests after it was played.
                             0 disables the limit. Default: 0
    qlx_mapCooldownHours   - a map played longer ago than this is available
                             again in any case. 0 means no such limit. Default: 8
"""

import random
import time

import minqlx

HISTORY_KEY = "minqlx:map_cooldown:history"
HISTORY_LENGTH = 100
SUGGESTIONS = 3


class map_cooldown(minqlx.Plugin):
    database = minqlx.database.Redis

    def __init__(self):
        super().__init__()
        self.set_cvar_once("qlx_mapCooldownMatches", "0")
        self.set_cvar_once("qlx_mapCooldownHours", "8")

        self.add_hook("game_end", self.handle_game_end)
        # Before essentials, which starts its vote pass timer in the same hook.
        self.add_hook("vote_called", self.handle_vote_called, priority=minqlx.PRI_HIGH)
        self.add_command("recent", self.cmd_recent)

    def handle_game_end(self, data):
        if data["ABORTED"]:
            return

        mapname = (data.get("MAP") or self.get_cvar("mapname")).lower()
        self.db.lpush(HISTORY_KEY, "{} {}".format(int(time.time()), mapname))
        self.db.ltrim(HISTORY_KEY, 0, HISTORY_LENGTH - 1)

    def handle_vote_called(self, caller, vote, args):
        # The engine ignores quotes around the words, so they must not hide a map.
        words = args.replace('"', " ").lower().split()
        if vote.strip('"').lower() != "map" or not words:
            return

        resting = self.resting_maps()
        if words[0] not in resting:
            return

        message = "^3{}^7 was played recently, you can vote for it again after ^3{}^7.".format(
            words[0], self.matches(resting[words[0]]))
        suggestions = self.suggest(resting)
        if suggestions:
            message += " Try ^2{}^7.".format("^7, ^2".join(suggestions))
        caller.tell(message)
        return minqlx.RET_STOP_ALL

    def cmd_recent(self, player, msg, channel):
        """Lists the maps that cannot be voted for yet."""
        resting = self.resting_maps()
        if not resting:
            player.tell("You can vote for any map now.")
            return

        player.tell("Played recently (matches left to wait): {}".format(
            ", ".join("^3{}^7 ({})".format(name, left) for name, left in resting.items())))

    def resting_maps(self):
        """Returns the maps that cannot be voted for, the latest first, with the
        number of matches left until each of them is available."""
        cooldown = self.get_cvar("qlx_mapCooldownMatches", int)
        if cooldown <= 0:
            return {}

        hours = self.get_cvar("qlx_mapCooldownHours", float)
        oldest = time.time() - hours * 3600 if hours > 0 else 0

        resting = {}
        for position, entry in enumerate(self.db.lrange(HISTORY_KEY, 0, cooldown - 1)):
            played_at, mapname = entry.split(" ", 1)
            if int(played_at) >= oldest and mapname not in resting:
                resting[mapname] = cooldown - position
        return resting

    def suggest(self, resting):
        """Returns a few random maps of the pool that can be voted for."""
        pool = getattr(self.plugins.get("essentials"), "mappool", None) or {}
        factory = self.get_cvar("g_factory")
        current = (self.get_cvar("mapname") or "").lower()
        available = [name for name, factories in pool.items()
                     if factory in factories and name not in resting and name != current]
        return random.sample(available, min(SUGGESTIONS, len(available)))

    @staticmethod
    def matches(count):
        return "{} more match{}".format(count, "" if count == 1 else "es")
