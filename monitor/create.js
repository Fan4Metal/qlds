"use strict";
/* Settings of a server that has none. The service on the host checks them and writes
   secret.cfg. Passwords of other servers never come here, it copies them itself. */
const createView = $("create");
const CREATE_TEXTS = ["name", "top", "bottom", "tags"], CREATE_PASSWORDS = ["rcon", "stats", "private"];
const createInput = key => $("create-" + key);
let createServer = null, createBusy = false;
// What the form filled in by itself. Anything else was typed and stays.
let createShown = {};

// 100 bits, without the characters that look alike.
const newPassword = () => Array.from(crypto.getRandomValues(new Uint8Array(20)),
  n => "abcdefghijkmnpqrstuvwxyz23456789"[n & 31]).join("");

function createFill(values) {
  for (const [key, value] of Object.entries(values)) {
    const input = createInput(key);
    if (input.value === (createShown[key] ?? "")) input.value = value;
    createShown[key] = String(value);
  }
}

// The server whose settings are taken, undefined for a clean start.
const createSource = () => latest.servers.find(s => s.port === +$("createSource").value);

function createBase() {
  const {slots, sources} = createServer.control.form, source = createSource();
  createFill({...(source ? sources[source.port] : {name:"", top:"", bottom:"", tags:"", owner:""}), slots});
  $("createKeep").disabled = !source;
  $("createKeep").textContent = source ? tr("Как у ") + source.name : tr("Как у другого сервера");
  if (!source) $("createPasswords").value = "new";
  createCheck();
}

// The request, or null while the form has a mistake.
function createCheck() {
  const source = createSource(), own = $("createPasswords").value === "new";
  $("createNew").hidden = !own;
  const mistake = {};
  const clean = value => !/[\x22\\;]/.test(value) && !/(?! )[\p{C}\p{Z}]/u.test(value);
  const typed = key => createInput(key).value.trim();
  const secret = (key, shortest) => /^[!-~]*$/.test(typed(key)) && clean(typed(key)) ?
    typed(key).length < shortest ? tr("Не меньше 8 символов") : "" : tr("Только латиница, цифры и знаки, кроме пробела и \" \\ ;");
  for (const key of CREATE_TEXTS) if (!clean(typed(key))) mistake[key] = tr("Без знаков \" \\ ;");
  if (!typed("name")) mistake.name = tr("Укажите название");
  if (!/^7656119\d{10}$/.test(typed("owner"))) mistake.owner = tr("17 цифр, начинается с 7656119");
  const slots = /^\d+$/.test(typed("slots")) ? +typed("slots") : 0;
  if (slots < 2 || slots > 64) mistake.slots = tr("От 2 до 64");
  mistake.join = secret("join", 0);
  if (own) for (const key of CREATE_PASSWORDS) mistake[key] = secret(key, 8);
  for (const key of [...CREATE_TEXTS, "owner", "slots", "join", ...CREATE_PASSWORDS]) {
    const input = createInput(key), hint = input.parentElement.querySelector("small");
    hint.dataset.note ??= hint.textContent;
    hint.textContent = mistake[key] || hint.dataset.note;
    hint.className = mistake[key] ? "warn" : "";
    input.setAttribute("aria-invalid", String(!!mistake[key]));
  }
  const valid = !Object.values(mistake).some(Boolean);
  $("createSave").disabled = !valid || createBusy;
  return valid ? {source:source?.port ?? null, slots, owner:typed("owner"), join:typed("join"),
    ...Object.fromEntries([...CREATE_TEXTS, ...(own ? CREATE_PASSWORDS : [])].map(key => [key, typed(key)]))} : null;
}

function openCreate(s) {
  createServer = s;
  createShown = {};
  createBusy = false;
  show("createTitle", tr("Новый сервер: ") + s.name);
  show("createNote", "");
  const sources = latest.servers.filter(other => other.port in s.control.form.sources);
  $("createSource").replaceChildren(...sources.map(other => new Option(other.name, other.port)), new Option(tr("Пустые настройки"), ""));
  $("createPasswords").value = sources.length ? "copy" : "new";
  for (const key of [...CREATE_TEXTS, "owner", "slots", "join"]) createInput(key).value = "";
  for (const key of CREATE_PASSWORDS) createInput(key).value = newPassword();
  show("createDownload", s.control.state !== "missing" ? "" : tr("Первый запуск может загрузить образ и карты.") +
    (latest.xdp?.settings && !latest.xdp.paused_until ? tr(" Фильтр XDP забанит источник загрузки, лучше сначала включить паузу в его параметрах.") : ""));
  createBase();
  $("launch").close();
  createView.showModal();
}

$("createSource").onchange = createBase;
$("createForm").oninput = createCheck;
$("createMake").onclick = () => {
  for (const key of CREATE_PASSWORDS) createInput(key).value = newPassword();
  createCheck();
};
$("createClose").onclick = $("createCancel").onclick = () => createView.close();
$("createForm").onsubmit = async ev => {
  ev.preventDefault();
  const form = createCheck(), s = createServer;
  if (!form || createBusy) return;
  createBusy = true;
  createCheck();
  const last = latest.servers.find(other => other.port === s.port).control?.last?.id;
  try {
    const res = await command("server", "create " + s.port + " " + JSON.stringify(form));
    if (!res.ok) throw Error(res.status);
    // The card shows the progress and the result.
    serverAsked.set(s.port, {time:Date.now(), last});
    createView.close();
    cards(latest);
  } catch {
    show("createNote", tr("Служба управления не ответила"));
  }
  createBusy = false;
  createCheck();
  refresh();
};
// Nothing typed here stays in the page.
createView.onclose = () => { for (const key of ["join", ...CREATE_PASSWORDS]) createInput(key).value = ""; };
