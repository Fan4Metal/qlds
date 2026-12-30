"use strict";
/* Messages to the players. The panel leaves them in the folder shared with the games, the
   plugin there writes them to the chat and names the last one in its next snapshot. */
const sayView = $("say");
const SAY_LENGTH = 200;
const SAY_COLORS = ["#8b98a5", "#ff5a5a", "#5ee26a", "#ffe04d", "#6d8dff", "#5fe3ef", "#ff7bf2", "#ffffff"];
const SAY_READY = [
  [tr("Перезагрузка через 5 минут"), tr("^3Сервер будет перезагружен через 5 минут. ^7Это займёт пару минут, возвращайтесь!")],
  [tr("Перезагрузка через минуту"), tr("^1Сервер перезагрузится через минуту. ^7Возвращайтесь через пару минут!")],
  [tr("После матча"), tr("^3После этого матча сервер будет перезапущен. ^7Возвращайтесь через минуту!")],
  [tr("Работы"), tr("^3На сервере идут технические работы, возможны лаги.")],
  [tr("Работы закончены"), tr("^2Работы закончены. ^7Спасибо за терпение!")]];
// Ports to leave out: servers that appear later are chosen by themselves.
const sayWithout = new Set();
// What was sent and to whom, until the games confirm it.
let sayAsked = null, sayShown = "";

// The text as the players see it: ^ and a digit change the color.
function sayColored(text) {
  let color = SAY_COLORS[7];
  return text.split(/(\^[0-7])/).flatMap(part => {
    if (/^\^[0-7]$/.test(part)) {
      color = SAY_COLORS[part[1]];
      return [];
    }
    const piece = node("span", part);
    piece.style.color = color;
    return part ? [piece] : [];
  });
}

const sayServers = () => latest.servers.filter(s => s.online);
// A plugin of an earlier version does not know the messages.
const sayPorts = () => sayServers().filter(s => s.heard != null && !sayWithout.has(s.port)).map(s => s.port);

function sayCheck() {
  const text = $("sayText").value.replace(/\s+/g, " ").trim(), bad = /[\x22\p{C}]/u.test(text), empty = !text.replace(/\^[0-7]/g, "").trim();
  $("sayPreview").replaceChildren(...sayColored(text));
  $("sayPreview").hidden = empty;
  show("sayHint", bad ? tr("Без кавычек \"") : tr("Цвета ^1…^7, осталось знаков ") + (SAY_LENGTH - $("sayText").value.length));
  $("sayHint").className = bad ? "warn" : "";
  $("sayText").setAttribute("aria-invalid", String(bad));
  const ports = sayPorts();
  const able = sayServers().filter(s => s.heard != null).length;
  $("sayAll").children[0].disabled = ports.length === able;
  $("sayAll").children[1].disabled = !ports.length;
  $("saySend").disabled = bad || empty || !ports.length || !!sayAsked;
  return bad || empty || !ports.length ? null : {text, center:$("sayCenter").checked, ports};
}

function sayNote(text, warn = false) {
  show("sayNote", text);
  $("sayNote").className = warn ? "warn" : "";
}

function sayState(data) {
  for (const button of document.querySelectorAll(".say-open")) button.disabled = !data.servers.some(s => s.online);
  if (sayAsked) {
    const left = sayAsked.servers.filter(s => (data.servers.find(now => now.port === s.port)?.heard ?? s.heard) === s.heard);
    const names = list => list.map(s => s.name).join(", ");
    if (!left.length) {
      sayNote(tr("Доставлено: ") + names(sayAsked.servers));
      sayAsked = null;
    } else if (Date.now() - sayAsked.time > 12000) {
      sayNote(tr("Нет подтверждения: ") + names(left), true);
      sayAsked = null;
    }
  }
  if (!sayView.open) return;
  const list = sayServers();
  // Redrawn only after a change, to keep the focus.
  const shown = JSON.stringify(list.map(s => [s.port, s.players.length, s.heard != null]));
  if (shown !== sayShown) {
    sayShown = shown;
    $("sayServers").replaceChildren(...list.map(s => {
      const label = node("label", ""), box = document.createElement("input");
      box.type = "checkbox";
      box.disabled = s.heard == null;
      box.checked = !box.disabled && !sayWithout.has(s.port);
      box.onchange = () => {
        sayWithout[box.checked ? "delete" : "add"](s.port);
        sayCheck();
      };
      label.append(box, node("span", s.name + " · " + tr("людей ") + s.players.length));
      return label;
    }));
    $("sayAll").hidden = list.length < 2;
    const old = list.filter(s => s.heard == null).map(s => s.name);
    show("sayOld", !list.length ? tr("Ни один сервер не запущен.") : old.length ?
      tr("Плагин старой версии, напишите в чате игры !reload monitoring: ") + old.join(", ") : "");
  }
  sayCheck();
}

for (const [title, text] of SAY_READY) {
  const button = node("button", title);
  button.type = "button";
  button.onclick = () => {
    $("sayText").value = text;
    sayNote("");
    sayCheck();
  };
  $("sayReady").append(button);
}
for (const button of document.querySelectorAll(".say-open")) button.onclick = () => {
  if (!latest) return;
  sayShown = "";
  if (!sayAsked) sayNote("");
  sayView.showModal();
  sayState(latest);
};
for (const button of $("sayAll").children) button.onclick = () => {
  for (const box of $("sayServers").querySelectorAll("input")) if (!box.disabled && box.checked !== (button.value === "all")) box.click();
};
$("sayText").oninput = sayCheck;
$("sayClose").onclick = () => sayView.close();
$("sayForm").onsubmit = async ev => {
  ev.preventDefault();
  const message = sayCheck();
  if (!message || sayAsked) return;
  sayAsked = {time:Date.now(), servers:sayServers().filter(s => message.ports.includes(s.port))};
  sayNote(tr("Отправлено, жду подтверждения…"));
  sayCheck();
  try {
    const res = await command("message", JSON.stringify(message));
    if (!res.ok) throw Error(res.status);
  } catch {
    sayAsked = null;
    sayNote(tr("Не удалось отправить сообщение"), true);
    sayCheck();
  }
  refresh();
};

// The line of the journal. The colors are left out.
const describeMessage = (text, ports) => tr("Сообщение игрокам: ") + text.replace(/\^[0-7]/g, "") +
  (ports.length > 1 ? " (" + ports.map(serverName).join(", ") + ")" : "");
