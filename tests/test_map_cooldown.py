"""Tests of the map_cooldown plugin: python3 -m unittest discover -s tests -v

They are not next to the plugin, because the server loads every .py file there.
"""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

STOP = object()


class Redis:
    def __init__(self):
        self.entries = []

    def lpush(self, key, value):
        self.entries.insert(0, value)

    def ltrim(self, key, first, last):
        self.entries = self.entries[first:last + 1]

    def lrange(self, key, first, last):
        return self.entries[first:last + 1]


class Plugin:
    def __init__(self):
        self.cvars = {"g_factory": "ffa", "mapname": "campgrounds"}
        self.db = Redis()
        pool = {"bloodrun": ["ffa"], "campgrounds": ["ffa"], "aerowalk": ["ffa"], "asylum": ["ffa"], "duelmap": ["duel"]}
        self.plugins = {"essentials": SimpleNamespace(mappool=pool)}

    def set_cvar_once(self, name, value):
        self.cvars.setdefault(name, value)

    def get_cvar(self, name, kind=str):
        return kind(self.cvars[name])

    def add_hook(self, *args, **options):
        pass

    add_command = add_hook


class MapCooldownTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "minqlx-plugins" / "map_cooldown.py"
        spec = importlib.util.spec_from_file_location("map_cooldown", path)
        self.module = importlib.util.module_from_spec(spec)
        minqlx = SimpleNamespace(Plugin=Plugin, database=SimpleNamespace(Redis=Redis), PRI_HIGH=1, RET_STOP_ALL=STOP)
        with patch.dict(sys.modules, minqlx=minqlx):
            spec.loader.exec_module(self.module)

        self.now = 1_000_000
        clock = patch.object(self.module.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

        self.plugin = self.module.map_cooldown()
        self.plugin.cvars["qlx_mapCooldownMatches"] = "3"
        self.told = []
        self.player = SimpleNamespace(tell=self.told.append)

    def play(self, *maps, aborted=False):
        for name in maps:
            self.plugin.handle_game_end({"ABORTED": aborted, "MAP": name})

    def rejected(self, args, vote="map"):
        return self.plugin.handle_vote_called(self.player, vote, args) is STOP

    def test_map_rests_for_the_set_number_of_matches(self):
        self.assertFalse(self.rejected("bloodrun"))
        self.play("bloodrun")
        self.assertTrue(self.rejected("bloodrun"))
        self.assertIn("осталось матчей: ^33^7", self.told[-1])
        self.play("aerowalk", "asylum")
        self.assertTrue(self.rejected("bloodrun"))
        self.assertIn("осталось матчей: ^31^7", self.told[-1])
        self.play("campgrounds")
        self.assertFalse(self.rejected("bloodrun"))

    def test_spelling_does_not_hide_the_map(self):
        self.play("BloodRun")
        for args in ("BLOODRUN", "bloodrun ffa", 'bloodrun" ffa', " bloodrun"):
            self.assertTrue(self.rejected(args), args)
        self.assertTrue(self.rejected("bloodrun", vote='"Map"'))

    def test_other_votes_pass(self):
        self.play("bloodrun")
        self.assertFalse(self.rejected("", vote="nextmap"))
        self.assertFalse(self.rejected("bloodrun", vote="kick"))
        self.assertFalse(self.rejected(""))
        self.assertEqual(self.told, [])

    def test_aborted_match_does_not_count(self):
        self.play("bloodrun", aborted=True)
        self.assertFalse(self.rejected("bloodrun"))

    def test_map_is_available_after_the_hours_pass(self):
        self.play("bloodrun")
        self.now += 8 * 3600 + 1
        self.assertFalse(self.rejected("bloodrun"))
        self.plugin.cvars["qlx_mapCooldownHours"] = "0"
        self.assertTrue(self.rejected("bloodrun"))

    def test_zero_matches_turn_the_limit_off(self):
        self.play("bloodrun")
        self.plugin.cvars["qlx_mapCooldownMatches"] = "0"
        self.assertFalse(self.rejected("bloodrun"))

    def test_suggests_only_available_maps_of_the_factory(self):
        self.play("bloodrun")
        self.assertEqual(set(self.plugin.suggest(self.plugin.resting_maps())), {"aerowalk", "asylum"})
        self.plugin.plugins = {}
        self.assertTrue(self.rejected("bloodrun"))
        self.assertNotIn("Можно", self.told[-1])

    def test_recent_lists_the_resting_maps(self):
        self.plugin.cmd_recent(self.player, ["!recent"], None)
        self.assertIn("любую карту", self.told[-1])
        self.play("bloodrun", "asylum", "bloodrun")
        self.plugin.cmd_recent(self.player, ["!recent"], None)
        self.assertIn("^3bloodrun^7 (3), ^3asylum^7 (2)", self.told[-1])

    def test_history_is_trimmed(self):
        self.play(*["bloodrun"] * (self.module.HISTORY_LENGTH + 5))
        self.assertEqual(len(self.plugin.db.entries), self.module.HISTORY_LENGTH)


if __name__ == "__main__":
    unittest.main()
