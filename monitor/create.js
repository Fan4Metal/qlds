"use strict";
/* A new server. The service on the host checks its settings, writes them down and starts it.
   Passwords of other servers never come here, it copies them itself. */
const createView = $("create");
const CREATE_TEXTS = ["title", "name", "top", "bottom", "tags"], CREATE_PASSWORDS = ["rcon", "stats", "private"];
const createInput = key => $("create-" + key);
// The request the service has not answered yet.
let createAsked = null;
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
// "FFA", or "FFA 2" if there is one already.
function createUnique(name, taken) {
  let result = name;
  for (let n = 2; name && taken.includes(result); n++) result = name + " " + n;
  return result;
}

function createBase() {
  const {modes, sources} = latest.new, source = createSource(), mode = modes.find(m => m.id === $("createMode").value);
  // The service puts a mark in place of the mode of the other server.
  const named = values => Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value.replaceAll("{mode}", mode.title).slice(0, 64)]));
  const values = named(source ? sources[source.port] : {name:"", top:"", bottom:"", tags:"", owner:""});
  // Players tell the servers apart by the name.
  const names = Object.entries(sources).map(([port, draft]) => named(draft).name);
  if (values.name && latest.servers.some(s => s.name.startsWith(mode.title))) values.name = createUnique(values.name, names).slice(0, 64);
  createFill({...values, title:createUnique(mode.title, latest.servers.map(s => s.name)), slots:mode.slots});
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
  for (const key of ["title", "name"]) if (!typed(key)) mistake[key] = tr("Укажите название");
  if (latest.servers.some(s => s.name.toLowerCase() === typed("title").toLowerCase())) mistake.title = tr("Такой сервер уже есть");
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
  $("createSave").disabled = !valid || !!createAsked;
  return valid ? {mode:$("createMode").value, source:source?.port ?? null, slots, owner:typed("owner"), join:typed("join"),
    ...Object.fromEntries([...CREATE_TEXTS, ...(own ? CREATE_PASSWORDS : [])].map(key => [key, typed(key)]))} : null;
}

function openCreate() {
  createShown = {};
  createAsked = null;
  show("createNote", "");
  const {modes, sources} = latest.new, known = latest.servers.filter(s => s.port in sources);
  $("createMode").replaceChildren(...modes.map(mode => new Option(mode.title, mode.id)));
  $("createSource").replaceChildren(...known.map(s => new Option(s.name, s.port)), new Option(tr("Пустые настройки"), ""));
  $("createPasswords").value = known.length ? "copy" : "new";
  for (const key of [...CREATE_TEXTS, "owner", "slots", "join"]) createInput(key).value = "";
  for (const key of CREATE_PASSWORDS) createInput(key).value = newPassword();
  // The image and the maps are there after the first server.
  show("createDownload", latest.servers.some(s => s.control?.state && s.control.state !== "missing") ? "" : tr("Первый запуск может загрузить образ и карты.") +
    (latest.xdp?.settings && !latest.xdp.paused_until ? tr(" Фильтр XDP забанит источник загрузки, лучше сначала включить паузу в его параметрах.") : ""));
  createBase();
  $("launch").close();
  createView.showModal();
}

// The answer of the service comes with the next state.
function createState(data) {
  if (!createAsked) return;
  const {request, time} = createAsked, answer = data.new?.created;
  if (answer?.request === request) {
    createAsked = null;
    if (!answer.error) return createView.close();
    show("createNote", tr("Не удалось создать: ") + answer.error);
  } else if (Date.now() - time > 15000) {
    createAsked = null;
    show("createNote", tr("Служба управления не ответила"));
  }
  createCheck();
}

$("createMode").onchange = $("createSource").onchange = createBase;
$("createForm").oninput = createCheck;
$("createMake").onclick = () => {
  for (const key of CREATE_PASSWORDS) createInput(key).value = newPassword();
  createCheck();
};
$("createClose").onclick = $("createCancel").onclick = () => createView.close();
$("createForm").onsubmit = async ev => {
  ev.preventDefault();
  const form = createCheck();
  if (!form || createAsked) return;
  createAsked = {request:newPassword(), time:Date.now()};
  show("createNote", "");
  createCheck();
  try {
    const res = await command("server", "create " + JSON.stringify({...form, request:createAsked.request}));
    if (!res.ok) throw Error(res.status);
  } catch {
    createAsked = null;
    show("createNote", tr("Служба управления не ответила"));
    createCheck();
  }
  refresh();
};
// Nothing typed here stays in the page.
createView.onclose = () => { for (const key of ["join", ...CREATE_PASSWORDS]) createInput(key).value = ""; };
