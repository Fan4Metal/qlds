"use strict";
/* When to restart or stop a server with people on it, or to reboot the host. The panel waits for
   the moment and warns them in the chat, so the page may be closed. */
const planView = $("plan");
// The server, or "host", and the action the dialog asks about.
let planned = null;
const PLAN_VERBS = {restart:[tr("Перезапуск"), tr("Перезапустить")], stop:[tr("Остановка"), tr("Остановить")],
  reboot:[tr("Перезагрузка хоста"), tr("Перезагрузить")]};

function describePlan({action, when, at}, now) {
  const left = at == null ? 0 : Math.max(0, Math.round(at - now));
  return PLAN_VERBS[action][0] + (at != null ? tr(" через ") + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") :
    when === "match" ? tr(" после матча") : tr(", когда все уйдут"));
}

const planWhen = () => $("planForm").elements.when.value;

function planState(data) {
  if (!planView.open) return;
  const host = planned.port === "host", s = data.servers.find(s => s.port === planned.port);
  // Stopped, or somebody else has asked for it already.
  if (host ? !hostAble(data) : !s?.online || !s.control?.state || s.control.busy) return planView.close();
  const servers = host ? data.servers.filter(s => s.online) : [s], people = servers.reduce((sum, s) => sum + s.players.length, 0);
  // A plugin of an earlier version says nothing in the chat or does not know about the match.
  const deaf = servers.filter(s => s.heard == null);
  show("planPeople", host ? people ? tr("Сейчас на серверах людей: ") + people + "." : tr("На серверах никого нет.") :
    people ? tr("Сейчас на сервере людей: ") + people + "." : tr("На сервере никого нет."));
  for (const input of $("planForm").elements.when) {
    input.disabled = input.value === "match" ? host || !s.match : /^\d/.test(input.value) && deaf.length === servers.length;
    if (input.value === "match") input.parentNode.hidden = host;
    if (input.disabled && input.checked) $("planForm").elements.when.value = "empty";
  }
  const when = planWhen(), unwarned = deaf.filter(s => s.players.length).map(s => s.name);
  show("planHint", when === "now" || when === "empty" ? "" :
    tr("Игроки увидят предупреждения в чате. Если все уйдут раньше, ждать не будет. Панель должна работать, страницу можно закрыть.") +
    (host && unwarned.length ? " " + tr("Не увидят их, там старый плагин: ") + unwarned.join(", ") + "." : ""));
}

function openPlan(s, action) {
  // Without a server, it is about the host.
  planned = {port:s?.port ?? "host", action};
  show("planTitle", PLAN_VERBS[action][1] + " " + (s?.name ?? tr("хост")) + "?");
  show("planSend", PLAN_VERBS[action][1]);
  show("planNote", "");
  $("planForm").elements.when.value = s?.match ? "match" : "5";
  planView.showModal();
  planState(latest);
}

async function sendPlan(text) {
  const res = await command("plan", text);
  if (!res.ok) throw Error(res.status);
  // The panel looks at the plans twice a second.
  setTimeout(refresh, 700);
}

async function dropPlan(port) {
  try {
    await sendPlan("cancel " + port);
  } catch {
    alert(port === "host" ? tr("Не удалось отменить. Обновите страницу и проверьте, что с хостом.") : tr("Не удалось отменить. Обновите страницу и проверьте, что с сервером."));
  }
}

$("planForm").onchange = () => planState(latest);
$("planClose").onclick = $("planCancel").onclick = () => planView.close();
$("planForm").onsubmit = async ev => {
  ev.preventDefault();
  const {port, action} = planned, when = planWhen();
  if (when === "now") {
    planView.close();
    if (port === "host") return rebootHost();
    return controlServer(latest.servers.find(s => s.port === port), action, true);
  }
  try {
    await sendPlan(action + " " + when + " " + port);
    planView.close();
  } catch {
    show("planNote", tr("Не удалось запланировать"));
  }
};
