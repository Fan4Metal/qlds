"""Restarts and stops of the servers and a reboot of the host that wait for their moment, with a word to the players."""
import json
import logging

# When: in so many minutes, after the match or as soon as nobody is there.
MINUTES = {"1": "минуту", "5": "5 минут", "10": "10 минут"}
MOMENTS = (*MINUTES, "match", "empty")
SOON, NOW, LATER, OFF = range(4)
# The place of a port in the plan for the host, the only one that can be rebooted.
HOST = 0
WORDS = {"restart": ("перезапущен", "перезапускается", "^7Это займёт минуту, возвращайтесь!", "Перезапуск отменён"),
         "stop": ("остановлен", "останавливается", "^7Спасибо за игру!", "Остановка отменена"),
         "reboot": ("перезагружен", "перезагружается", "^7Это займёт пару минут, возвращайтесь!", "Перезагрузка отменена")}
# Seconds between the last word and the end, to read it and to look at the scores.
FAREWELL = 10
# An empty server may be changing the map.
EMPTY = 10
# A plan that could not be carried out in time, in seconds, is dropped.
LATE = 60


class Plans:
    """`say(now, text, center, port)` writes to the chat, `act(action, port)` asks the control
    service. The plans are kept in a file for a restart of the panel."""
    def __init__(self, path, say, act):
        self.path, self.say, self.act = path, say, act
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.plans = {int(port): dict(action=plan["action"], when=plan["when"], at=plan["at"], told=plan["told"], empty=None)
                          for port, plan in saved.items() if plan["action"] in WORDS and plan["when"] in MOMENTS}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.plans = {}

    def store(self):
        temp = self.path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(self.plans), encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            logging.exception("Cannot store the planned restarts")

    def tell(self, now, port, text, center=False):
        try:
            self.say(now, text, center, port)
        except OSError:
            logging.exception("Cannot tell the players about a planned restart")

    def add(self, now, port, action, when):
        """A later plan takes the place of the previous one. `told` is the time left, in seconds,
        that the players heard about last."""
        minutes = int(when) if when in MINUTES else None
        self.plans[port] = dict(action=action, when=when, at=now + minutes * 60 if minutes else None,
                                told=minutes * 60 if minutes else None, empty=None)
        words = WORDS[action]
        if when != "empty":
            moment = f"Сервер будет {words[SOON]} через {MINUTES[when]}." if minutes else f"После этого матча сервер будет {words[SOON]}."
            self.tell(now, port, f"^3{moment} {words[LATER]}", center=when == "1")
        self.store()

    def cancel(self, now, port):
        plan = self.plans.pop(port, None)
        if not plan:
            return False
        if plan["when"] != "empty":
            self.tell(now, port, f"^2{WORDS[plan['action']][OFF]}, ^7играем дальше.")
        self.store()
        return True

    def check(self, now, servers):
        """Carry out what is due. The rows of the servers get their plans, for the page."""
        before = json.dumps(self.plans)
        rows = {server["port"]: server for server in servers}
        for port, plan in list(self.plans.items()):
            if port not in self.plans:
                continue
            row = rows.get(port)
            control = row and row["control"]
            if control and (control["stopped"] or control["busy"]) or plan["at"] and now > plan["at"] + LATE:
                # Somebody was faster, or the control service does not answer.
                del self.plans[port]
            elif control and self.due(now, port, plan, row):
                try:
                    self.act(plan["action"], port)
                    # The reboot restarts the servers too.
                    self.plans = {other: later for other, later in self.plans.items()
                                  if other != port and (port != HOST or later["action"] != "restart")}
                except OSError:
                    if not plan.get("failed"):
                        logging.exception("Cannot carry out a planned restart")
                    plan["failed"] = True
        if json.dumps(self.plans) != before:
            self.store()
        for port, plan in self.plans.items():
            if port in rows:
                rows[port]["plan"] = {key: plan[key] for key in ("action", "when", "at")}

    def due(self, now, port, plan, row):
        if row["online"]:
            if row["players"]:
                plan["empty"] = None
            elif plan["empty"] is None:
                plan["empty"] = now
            # Nobody to wait for.
            if plan["empty"] is not None and now - plan["empty"] >= EMPTY:
                return True
        if plan["when"] == "match" and plan["at"] is None and row["online"] and not row.get("match"):
            plan.update(at=now + FAREWELL, told=60)
        if plan["at"] is None:
            return False
        left, words = plan["at"] - now, WORDS[plan["action"]]
        if left <= FAREWELL < plan["told"]:
            plan["told"] = FAREWELL
            self.tell(now, port, f"^1Сервер {words[NOW]} через {FAREWELL} секунд. {words[LATER]}", center=True)
        elif FAREWELL < left <= 60 < plan["told"]:
            plan["told"] = 60
            self.tell(now, port, f"^3Сервер будет {words[SOON]} через минуту. {words[LATER]}", center=True)
        return left <= 0
