"""The rules from autoexec.cfg that the panel can change: the start of a match, the votes, the plugins.
Used by control.py.

Only what the factory of a mode leaves alone, because it is stronger than the configs: the time
limit, for example, always comes from it. A rule that is as in the project has no line in
secret.cfg, so an update of the project can change it.
"""
import re
from typing import NamedTuple, Optional


class Rule(NamedTuple):
    cvar: str
    low: int
    high: int
    # What the game or the plugin does without a setting.
    default: int
    # None for every mode.
    modes: Optional[tuple] = None
    # The config holds this part of the value: 33 is "0.33".
    scale: int = 1


RULES = {
    "ready": Rule("sv_warmupReadyPercentage", 1, 100, 51, scale=100),
    "warmup": Rule("g_warmupDelay", 0, 120, 15),
    "force": Rule("g_warmupReadyDelay", 0, 600, 0),
    "idle": Rule("g_inactivity", 0, 3600, 0),
    "alltalk": Rule("g_alltalk", 0, 1, 0),
    "reserved": Rule("sv_privateClients", 0, 16, 0),
    # The factories of the other modes have their own.
    "weapon": Rule("g_weaponrespawn", 1, 60, 5, ("ffa",)),
    "timers": Rule("g_itemtimers", 0, 1, 1, ("ffa",)),
    "vote": Rule("g_allowVote", 0, 1, 1),
    "specvote": Rule("g_allowSpecVote", 0, 1, 0),
    "midvote": Rule("g_allowVoteMidGame", 0, 1, 0),
    "votelimit": Rule("g_voteLimit", 0, 20, 0),
    # Of the plugins essentials and map_cooldown.
    "pass": Rule("qlx_votepassThreshold", 1, 100, 33, scale=100),
    "rest": Rule("qlx_mapCooldownMatches", 0, 50, 0),
    # The callvotes that are switched off, one bit each. The panel shows the main ones.
    "votes": Rule("g_voteFlags", 0, 65535, 0),
}
PLUGINS = "qlx_plugins"
# Without these there are no permissions, no commands to load a plugin and nobody in the panel.
NEEDED = ("monitoring", "permission", "plugin_manager")
PLUGIN = re.compile("[A-Za-z0-9_]{1,40}")
# Every cvar here, for a server that takes the settings of another mode.
CVARS = (*(rule.cvar for rule in RULES.values()), PLUGINS)


def of_mode(mode):
    return {key: rule for key, rule in RULES.items() if rule.modes is None or mode in rule.modes}


def read(rule, text, get):
    """The value in a config, None without one or with something the panel cannot show."""
    try:
        value = round(float(get(text or "", rule.cvar)) * rule.scale)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if rule.low <= value <= rule.high else None


def write(rule, value):
    return f"{value / rule.scale:g}" if rule.scale > 1 else str(value)


def available(folder):
    """The plugins on the host, those that the owner has added too."""
    return sorted(path.stem for path in folder.glob("*.py") if PLUGIN.fullmatch(path.stem) and path.stem != "__init__")


def listed(text, get):
    """The plugins a config names, None if it does not."""
    value = get(text or "", PLUGINS)
    return sorted(set(filter(PLUGIN.fullmatch, map(str.strip, value.split(","))))) if value else None


def current(mode, own, common, folder, get):
    """What the form shows: {rule: [the server's own value or None, that of the mode]} and the same of the plugins."""
    values = {}
    for key, rule in of_mode(mode).items():
        default = read(rule, common, get)
        values[key] = [read(rule, own, get), rule.default if default is None else default]
    every = available(folder)
    # An empty list in the configs means all of them.
    return dict(rules=values, plugins=dict(own=listed(own, get), default=listed(common, get) or every, all=every))


def check(form, before):
    """The rules and the plugins of a form, `before` is what current() told."""
    rules = form.get("rules", {})
    if not isinstance(rules, dict) or not rules.keys() <= before["rules"].keys():
        raise ValueError("Unknown rules in the request")
    for key, value in rules.items():
        rule = RULES[key]
        if value is not None and (type(value) is not int or not rule.low <= value <= rule.high):
            raise ValueError(f"{rule.cvar} must be from {write(rule, rule.low)} to {write(rule, rule.high)}")
    plugins = form.get("plugins")
    if plugins is None:
        return
    known = {*before["plugins"]["all"], *(before["plugins"]["own"] or ())}
    if not isinstance(plugins, list) or not all(isinstance(name, str) and name in known for name in plugins):
        raise ValueError("Unknown plugin")
    missing = [name for name in NEEDED if name not in plugins and name in known]
    if missing:
        raise ValueError(f"The panel needs the plugin {missing[0]}")


def change(text, form, before, put, cut):
    """The config with the changes. None in the form stands for "as in the mode"."""
    for key, value in form.get("rules", {}).items():
        own, default = before["rules"][key]
        if value == default:
            value = None
        if value != own:
            text = cut(text, RULES[key].cvar) if value is None else put(text, RULES[key].cvar, write(RULES[key], value))
    if "plugins" in form:
        plugins = form["plugins"] and sorted(set(form["plugins"]))
        if plugins == sorted(before["plugins"]["default"]):
            plugins = None
        if plugins != before["plugins"]["own"]:
            text = cut(text, PLUGINS) if plugins is None else put(text, PLUGINS, ", ".join(plugins))
    return text
