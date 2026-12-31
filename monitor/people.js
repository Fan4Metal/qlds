"use strict";
/* Permissions and bans of the players. The service on the host reads and changes them in Redis,
   where minqlx keeps them, and in access.txt, the list of the game itself. */
const rightsView = $("rights");
const RIGHTS_LEVELS = [tr("0 — обычный игрок"), tr("1 — помощник: команды, пауза, мут"), tr("2 — модератор: кик, бан, смена карты"),
  tr("3 — модератор и рейтинги"), tr("4 — модератор и сообщение дня"), tr("5 — всё, включая rcon и права других")];
const RIGHTS_ROLES = {"":tr("нет"), mod:tr("модератор"), admin:tr("админ")};
const RIGHTS_TERMS = [[3600, tr("1 час")], [86400, tr("1 день")], [604800, tr("1 неделя")], [2592000, tr("30 дней")], [31536000, tr("1 год")], [1577836800, tr("навсегда")]];
// As in people.py.
const RIGHTS_FORBIDDEN = "\u0022\u005c;%";
// What the service told last, names known from elsewhere, the open tab and the request in progress.
let rightsKnown = null, rightsNames = {}, rightsTab = "levels", rightsAsked = null;

const rightsName = steam => rightsKnown?.people?.[steam]?.name || rightsNames[steam] ||
  latest.servers.flatMap(s => s.players || []).find(p => p.steam === steam)?.name || "";
const rightsPlaces = ports => ports.length === rightsKnown.ports.length && ports.length > 1 ? tr("все серверы") : ports.map(serverName).join(", ");
const rightsId = () => $("rightsSteam").value.match(/7656119\d{10}(?!\d)/)?.[0] || "";
const rightsPorts = () => [...$("rightsServers").querySelectorAll("input:checked")].map(box => +box.value);
// A ban for 50 years.
const rightsEnd = end => end - Date.now() / 1000 > 20 * 31536000 ? tr("навсегда") : tr("до ") + stamp(end);
const rightsTerm = seconds => RIGHTS_TERMS.find(([term]) => term === seconds)?.[1] ?? duration(seconds);

function rightsNote(text, warn = true) {
  show("rightsNote", text);
  $("rightsNote").className = warn ? "warn" : "";
}

// {what it says: ports}, for values that are the same on several servers.
function rightsGroups(values, words) {
  const groups = new Map();
  for (const [port, value] of Object.entries(values)) groups.set(words(value), [...groups.get(words(value)) || [], +port]);
  return [...groups].map(([text, ports]) => text + " · " + rightsPlaces(ports));
}

function rightsRow(steam, facts, title, act) {
  const line = node("div", ""), text = node("div", ""), head = node("b", "");
  head.append(nick(rightsName(steam) || steam, steam));
  text.append(head, ...facts.map(fact => node("span", fact)));
  line.append(text);
  if (act) {
    const button = node("button", title);
    button.type = "button";
    button.disabled = !!rightsAsked;
    button.onclick = act;
    line.append(button);
  }
  return line;
}

function rightsDraw() {
  const people = Object.entries(rightsKnown?.people || {}).sort(([a], [b]) => rightsName(a).localeCompare(rightsName(b), LOCALE));
  const able = people.filter(([, p]) => p.owner.length || Object.keys(p.levels).length || p.role && p.role !== "ban");
  const banned = people.filter(([, p]) => Object.keys(p.bans).length || p.role === "ban");
  const levels = rightsTab === "levels";
  $("rightsTabs").children[0].textContent = tr("Права ") + able.length;
  $("rightsTabs").children[1].textContent = tr("Баны ") + banned.length;
  for (const button of $("rightsTabs").children) button.setAttribute("aria-pressed", String(button.value === rightsTab));
  $("rightsLevels").hidden = !levels;
  $("rightsBans").hidden = levels;
  show("rightsWhat", levels ? tr("Выдать или изменить права") : tr("Забанить"));
  show("rightsSave", levels ? tr("Сохранить права") : tr("Забанить"));
  $("rightsRows").replaceChildren(...levels ? able.map(([steam, p]) => rightsRow(steam, [
    ...(p.owner.length ? [tr("владелец · ") + rightsPlaces(p.owner)] : []),
    ...rightsGroups(p.levels, level => tr("уровень ") + level),
    ...(p.role && p.role !== "ban" ? [tr("в самой игре: ") + RIGHTS_ROLES[p.role]] : [])], tr("Изменить"), () => rightsFill(steam))) :
    banned.map(([steam, p]) => rightsRow(steam, [...rightsGroups(p.bans, ban => rightsEnd(ban.end) + (ban.reason ? " · " + ban.reason : "")),
      ...(p.role === "ban" ? [tr("навсегда · все серверы, в access.txt")] : [])], tr("Снять бан"), () => rightsUnban(steam))));
  if (!(levels ? able : banned).length) $("rightsRows").append(node("p", !rightsKnown ? "" : levels ? tr("Прав пока ни у кого нет.") : tr("Забаненных нет.")));
  rightsCheck();
}

function rightsCheck() {
  const steam = rightsId(), typed = $("rightsSteam").value.trim(), levels = rightsTab === "levels", ports = rightsPorts();
  const wrong = [...$("rightsReason").value].some(char => RIGHTS_FORBIDDEN.includes(char));
  show("rightsWho", !typed ? tr("17 цифр или ссылка на профиль с ними") : steam ? rightsName(steam) || tr("Ещё не заходил на эти серверы") : tr("Это не SteamID64"));
  $("rightsWho").className = typed && !steam ? "warn" : "";
  show("rightsReasonHint", wrong ? tr("Без кавычек, точки с запятой, процента и обратной черты") : tr("Необязательно, увидит сам игрок"));
  $("rightsReasonHint").className = wrong ? "warn" : "";
  $("rightsSave").disabled = !!rightsAsked || !rightsKnown || !steam || (levels ? !ports.length && !rightsRole(steam) : !ports.length || wrong);
}

// The new role of the game, null if it stays.
const rightsRole = steam => {
  const role = $("rightsRole").value, now = rightsKnown?.people?.[steam]?.role || "";
  return role === (now === "ban" ? "" : now) ? null : {role};
};

function rightsFill(steam) {
  const person = rightsKnown?.people?.[steam], levels = person?.levels || {}, highest = Math.max(0, ...Object.values(levels));
  $("rightsSteam").value = steam;
  $("rightsLevel").value = highest;
  $("rightsRole").value = person?.role === "ban" ? "" : person?.role || "";
  for (const box of $("rightsServers").querySelectorAll("input")) box.checked = rightsTab !== "levels" || !highest || levels[box.value] === highest;
  rightsNote("");
  rightsCheck();
  $("rightsWhat").scrollIntoView({block:"nearest"});
}

function rightsServers() {
  $("rightsServers").replaceChildren(...rightsKnown.ports.map(port => {
    const label = node("label", ""), box = document.createElement("input");
    box.type = "checkbox";
    box.value = port;
    box.checked = true;
    label.append(box, serverName(port));
    return label;
  }));
}

// Asked once, a change must not be made twice. True if it is done.
async function rightsAsk(form) {
  const request = rightsAsked = newPassword(), end = Date.now() + 15000;
  rightsNote(tr("Загрузка…"), false);
  rightsDraw();
  let answer = null;
  try {
    const res = await command("server", "people " + JSON.stringify({...form, request}));
    if (!res.ok) throw Error(res.status);
    while (!answer && Date.now() < end) {
      await new Promise(done => setTimeout(done, 250));
      const got = await fetch("/people?" + request, {signal:AbortSignal.timeout(5000)});
      if (got.ok) answer = await got.json();
    }
  } catch { /* Told below. */ }
  if (request !== rightsAsked) return false;
  rightsAsked = null;
  if (answer && !answer.error) {
    const first = !rightsKnown;
    rightsKnown = answer;
    if (first) rightsServers();
  }
  rightsNote(!answer ? tr("Служба управления не ответила") : answer.error ? tr("Не получилось: ") + answer.error : "");
  rightsDraw();
  refresh();
  return !!answer && !answer.error;
}

async function rightsUnban(steam) {
  if (!confirm(tr("Снять бан с ") + (rightsName(steam) || steam) + "?")) return;
  const person = rightsKnown.people[steam];
  if (await rightsAsk({do:"unban", steam, name:rightsName(steam), ports:Object.keys(person.bans).map(Number), ...(person.role === "ban" ? {role:""} : {})})) rightsNote(tr("Бан снят"), false);
}

async function openRights(steam = "", name = "") {
  if (steam) rightsNames[steam] = name;
  rightsKnown = rightsAsked = null;
  rightsTab = "levels";
  $("rightsServers").replaceChildren();
  $("rightsReason").value = "";
  $("rightsTerm").value = 86400;
  rightsFill(steam);
  rightsDraw();
  rightsView.showModal();
  if (await rightsAsk({do:"list"})) rightsFill(steam || rightsId());
}

function rightsState(data) {
  $("rightsOpen").hidden = !data.rights;
  $("playerRights").hidden = !data.rights || !/^7656119\d{10}$/.test(cardId || "");
}

for (const [i, text] of RIGHTS_LEVELS.entries()) $("rightsLevel").add(new Option(text, i));
for (const [value, text] of Object.entries(RIGHTS_ROLES)) $("rightsRole").add(new Option(text, value));
for (const [value, text] of RIGHTS_TERMS) $("rightsTerm").add(new Option(text, value));
$("rightsOpen").onclick = () => openRights();
$("playerRights").onclick = () => openRights(cardId, $("playerName").textContent);
$("rightsClose").onclick = () => rightsView.close();
rightsView.onclose = () => { rightsAsked = null; };
for (const button of $("rightsTabs").children) button.onclick = () => {
  rightsTab = button.value;
  rightsFill(rightsId() || $("rightsSteam").value);
  rightsDraw();
};
$("rightsForm").oninput = ev => {
  // A player who is known already comes with the present permissions.
  if (ev.target === $("rightsSteam") && rightsId() && rightsKnown?.people?.[rightsId()]) return rightsFill(rightsId());
  rightsCheck();
};
$("rightsForm").onsubmit = async ev => {
  ev.preventDefault();
  if ($("rightsSave").disabled) return;
  const steam = rightsId(), name = rightsName(steam), ports = rightsPorts(), who = name || steam;
  if (rightsTab === "levels") {
    const level = +$("rightsLevel").value;
    if (level === 5 && ports.length && !confirm(tr("Уровень 5 даёт полный доступ к серверу, включая rcon. Выдать его: ") + who + "?")) return;
    if (await rightsAsk({do:"rights", steam, name, ports, level:ports.length ? level : null, ...rightsRole(steam)})) rightsNote(tr("Права сохранены"), false);
    return;
  }
  const seconds = +$("rightsTerm").value;
  if (!confirm(tr`Забанить ${who}, ${rightsTerm(seconds)}? Серверы: ${rightsPlaces(ports)}`)) return;
  const old = latest.servers.filter(s => ports.includes(s.port) && s.online && !s.kicks && s.players.some(p => p.steam === steam));
  if (await rightsAsk({do:"ban", steam, name, ports, seconds, reason:$("rightsReason").value.trim()})) rightsNote(old.length ?
    tr("Забанен, но останется в игре до выхода: старый плагин monitoring на ") + old.map(s => s.name).join(", ") + tr(". Обновит его команда !reload monitoring в игре.") :
    tr("Забанен"), !!old.length);
};
