"use strict";
/* The whitelist of the XDP filter, a part of the dialog with its settings. The service on the host
   writes it: the filter itself does not let the panel change this list. */
// What the service told last: {entries, ssh:{address: entries that cover it}}. The request in progress.
let whiteKnown = null, whiteAsked = null;

const WHITE_SELF = "127.0.0.1";
const whiteInput = $("whiteAddress");

function whiteNote(text, warn = true) {
  show("whiteNote", text);
  $("whiteNote").className = warn ? "warn" : "";
}

// {bits, start} of an IPv4 address or network, null if it is none.
function whiteParse(text) {
  const parts = text.trim().match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:\/(\d{1,2}))?$/);
  if (!parts || parts.slice(1, 5).some(part => part > 255 || /^0\d/.test(part)) || parts[5] > 32) return null;
  return {bits:+(parts[5] ?? 32), start:parts.slice(1, 5).reduce((sum, part) => sum * 256 + +part, 0)};
}

function whiteRow(text, about, title, act) {
  const line = node("div", ""), words = node("div", "");
  words.append(node("b", text), ...about.map(fact => node("span", fact)));
  line.append(words);
  if (act) {
    const button = node("button", title);
    button.type = "button";
    button.disabled = !!whiteAsked;
    button.onclick = act;
    line.append(button);
  }
  return line;
}

function whiteDraw() {
  const ssh = Object.entries(whiteKnown?.ssh || {}), outsiders = ssh.filter(([, entries]) => !entries.length);
  $("whiteRows").replaceChildren(
    ...outsiders.map(([address]) => whiteRow(address, [tr("Не в списке, но сейчас подключён по SSH")], tr("Добавить"), () => whiteChange("add", address))),
    ...(whiteKnown?.entries || []).map(entry => {
      const inside = ssh.filter(([, entries]) => entries.includes(entry)).map(([address]) => address);
      return whiteRow(entry, [...(entry === WHITE_SELF ? [tr("Сам сервер")] : []),
        ...(inside.length ? [tr("Сейчас подключён по SSH") + (inside[0] === entry ? "" : ": " + inside.join(", "))] : [])],
      tr("Убрать"), entry !== WHITE_SELF && (() => whiteRemove(entry)));
    }));
  whiteCheck();
}

function whiteCheck() {
  const typed = whiteInput.value.trim(), parsed = whiteParse(typed);
  const good = parsed && parsed.bits >= 16;
  show("whiteHint", !typed || good ? (parsed && parsed.bits < 32 ? tr("Адресов в сети: ") + fmt(2 ** (32 - parsed.bits)) : tr("Например, 203.0.113.7 или 203.0.113.0/24")) :
    parsed ? tr("Сеть не крупнее /16") : tr("Это не адрес IPv4 и не сеть"));
  $("whiteHint").className = !typed || good ? "" : "warn";
  $("whiteAdd").disabled = !good || !whiteKnown || !!whiteAsked;
}

// True if it is done.
async function whiteAsk(form) {
  const request = whiteAsked = newPassword();
  whiteNote(tr("Загрузка…"), false);
  whiteDraw();
  const answer = await askService("whitelist", form, request);
  // The dialog was closed or opened again.
  if (request !== whiteAsked) return false;
  whiteAsked = null;
  if (answer?.entries) whiteKnown = answer;
  whiteNote(!answer ? tr("Служба управления не ответила") : answer.error ? tr("Не получилось: ") + answer.error : "");
  whiteDraw();
  if (form.do !== "list") refresh();
  return !!answer && !answer.error;
}

async function whiteChange(action, address) {
  if (!await whiteAsk({do:action, address})) return false;
  whiteNote(action === "add" ? tr("Добавлено, действует сразу") : tr("Убрано, действует сразу"), false);
  return true;
}

function whiteRemove(entry) {
  // The connection of the administrator may be the only one that this entry protects.
  const alone = Object.entries(whiteKnown.ssh).filter(([, entries]) => entries.length === 1 && entries[0] === entry).map(([address]) => address);
  if (confirm(tr("Убрать из белого списка: ") + entry + "?" +
    (alone.length ? tr(" Оттуда сейчас открыт SSH: ") + alone.join(", ") + tr(". Большая загрузка с этого адреса сможет привести к бану.") : ""))) whiteChange("remove", entry);
}

function openWhite() {
  whiteKnown = whiteAsked = null;
  whiteInput.value = "";
  $("white").hidden = !latest.whitelist;
  whiteDraw();
  if (latest.whitelist) whiteAsk({do:"list"});
}

filterView.addEventListener("close", () => { whiteAsked = null; });
whiteInput.oninput = whiteCheck;
$("whiteForm").onsubmit = async ev => {
  ev.preventDefault();
  if ($("whiteAdd").disabled) return;
  if (await whiteChange("add", whiteInput.value.trim())) {
    whiteInput.value = "";
    whiteCheck();
  }
};
