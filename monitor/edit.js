"use strict";
/* The settings and the maps of a server that exists. The service on the host writes them down,
   the game reads them at its next start. Uses the checks of create.js. */
const editView = $("edit");
const EDIT_TEXTS = ["name", "top", "bottom", "tags"];
const editInput = key => $("edit-" + key);
// What the panel knows about the server, the chosen maps and the request without an answer yet.
let edited = null, editMaps = new Set(), editAsked = null;

const sameMaps = (a, b) => a.size === b.size && [...a].every(name => b.has(name));
// The maps that the project gives this mode.
const modeMaps = () => new Set(Object.entries(edited.known[edited.mode] ?? {}).filter(([, on]) => on).map(([name]) => name));

// The request, or null while the form has a mistake.
function editCheck() {
  const typed = key => editInput(key).value.trim(), join = $("editJoin").value, own = $("editPasswords").value === "new";
  $("editJoinNew").hidden = join !== "new";
  $("editNew").hidden = !own;
  const keys = [...EDIT_TEXTS, "owner", "slots", "playing", "join", ...CREATE_PASSWORDS, ...(edited.deletable ? ["title"] : [])];
  const mistake = commonMistakes(typed, EDIT_TEXTS);
  if (edited.deletable) mistake.title = titleMistake(typed("title"), edited.port);
  const playing = !typed("playing") ? 0 : /^\d+$/.test(typed("playing")) ? +typed("playing") : 65;
  if (playing > 64) mistake.playing = tr("До 64");
  if (join === "new") mistake.join = typed("join") ? secretMistake(typed("join"), 0) : tr("Введите пароль");
  if (own) for (const key of CREATE_PASSWORDS) mistake[key] = secretMistake(typed(key), 8);
  showMistakes(editInput, keys, mistake);
  const wrong = Object.keys(mistake).some(key => mistake[key]);
  show("editMapsNote", !editMaps.size ? tr("Выберите хотя бы одну карту") : sameMaps(editMaps, modeMaps()) ?
    tr("Список как в режиме, обновляется вместе с проектом") : tr("Свой список этого сервера"));
  $("editMapsNote").className = editMaps.size ? "" : "warn";
  // Seen from the other tab too.
  $("editTabs").firstElementChild.textContent = tr("Основное") + (wrong ? " ⚠" : "");
  $("editDefault").disabled = sameMaps(editMaps, modeMaps());
  show("editMapsTab", tr("Карты") + " · " + editMaps.size);
  $("editSave").disabled = wrong || !editMaps.size || !!editAsked;
  if (wrong || !editMaps.size) return null;
  const maps = sameMaps(editMaps, new Set(edited.maps)) ? {} : {maps:sameMaps(editMaps, modeMaps()) ? null : [...editMaps].sort()};
  return {...Object.fromEntries(EDIT_TEXTS.map(key => [key, typed(key)])), owner:typed("owner"), slots:+typed("slots"), playing, ...maps,
    ...(edited.deletable ? {title:typed("title")} : {}), ...($("editStart").value !== edited.start ? {start:$("editStart").value} : {}),
    ...(join === "keep" ? {} : {join:join === "new" ? typed("join") : ""}),
    ...(own ? Object.fromEntries(CREATE_PASSWORDS.map(key => [key, typed(key)])) : {})};
}

function editList() {
  const words = $("editSearch").value.trim().toLowerCase(), which = $("editFilter").value;
  const own = edited.known[edited.mode] ?? {}, all = new Set([...edited.maps, ...Object.values(edited.known).flatMap(maps => Object.keys(maps))]);
  const listed = [...all].filter(name => name.includes(words) && (which === "all" || editMaps.has(name) || which === "mode" && name in own)).sort();
  $("editRows").replaceChildren(...listed.map(name => {
    const label = node("label", ""), box = document.createElement("input"), minutes = edited.played[name];
    box.type = "checkbox";
    box.value = name;
    box.checked = editMaps.has(name);
    label.append(box, node("span", name), node("small", minutes ? minutes < 60 ? minutes + tr(" мин") : fmt(minutes / 60, 0, tr(" ч")) : ""));
    return label;
  }));
  if (!listed.length) $("editRows").append(node("p", tr("Таких карт нет")));
  editFirst();
}

// The first map is one of the chosen, unless the config says otherwise.
function editFirst(value = $("editStart").value) {
  const names = [...editMaps].sort();
  if (value && !editMaps.has(value)) names.unshift(value);
  $("editStart").replaceChildren(new Option(tr("Случайная из списка"), ""),
    ...names.map(name => new Option(name + (editMaps.has(name) ? "" : tr(" (нет в списке)")), name)));
  $("editStart").value = value;
}

function editTab(name) {
  $("editMain").hidden = name !== "main";
  $("editMaps").hidden = name !== "maps";
  for (const button of $("editTabs").children) button.setAttribute("aria-pressed", String(button.value === name));
}

async function openEdit(s) {
  let data;
  try {
    const res = await fetch("/settings?" + s.port, {signal:AbortSignal.timeout(5000)});
    if (!res.ok) throw Error(res.status);
    data = await res.json();
  } catch {
    return alert(tr("Не удалось прочитать настройки сервера"));
  }
  edited = {...data, port:s.port, deletable:s.control.deletable};
  editMaps = new Set(edited.maps);
  editAsked = null;
  show("editTitle", tr("Настройки ") + s.name);
  for (const key of ["title", ...EDIT_TEXTS, "owner", "slots"]) editInput(key).value = edited[key];
  editInput("playing").value = edited.playing || "";
  editInput("title").parentElement.hidden = !edited.deletable;
  $("editJoin").replaceChildren(new Option(edited.locked ? tr("Оставить прежний") : tr("Без пароля, вход для всех"), "keep"),
    ...(edited.locked ? [new Option(tr("Убрать, вход для всех"), "none")] : []), new Option(tr("Новый пароль"), "new"));
  $("editPasswords").value = "keep";
  for (const key of CREATE_PASSWORDS) editInput(key).value = newPassword();
  $("editSearch").value = "";
  $("editFilter").value = "mode";
  editFirst(edited.start);
  editList();
  editTab("main");
  editDone(false);
  show("editNote", "");
  editCheck();
  if ($("launch").open) $("launch").close();
  editView.showModal();
}

// After saving, only the restart is left to do.
function editDone(done) {
  $("editSaved").hidden = !done;
  $("editSave").hidden = $("editBody").hidden = done;
  show("editCancel", done ? tr("Закрыть") : tr("Отмена"));
}

// The answer of the service comes with the next state.
function editState(data) {
  if (!editView.open) return;
  const s = data.servers.find(s => s.port === edited.port);
  if (!s) return editView.close();
  if (!editAsked) return;
  const answer = data.new?.saved;
  if (answer?.request === editAsked.request) {
    editAsked = null;
    if (answer.error) show("editNote", tr("Не удалось сохранить: ") + answer.error);
    else if (s.control?.changed) return editDone(true);
    // Stopped, or nothing was different.
    else return editView.close();
  } else if (Date.now() - editAsked.time > 15000) {
    editAsked = null;
    show("editNote", tr("Служба управления не ответила"));
  }
  editCheck();
}

$("editForm").oninput = ev => {
  if (ev.target.parentElement.parentElement === $("editRows")) {
    editMaps[ev.target.checked ? "add" : "delete"](ev.target.value);
    editFirst();
  } else if (ev.target === $("editSearch") || ev.target === $("editFilter")) editList();
  editCheck();
};
for (const button of $("editTabs").children) button.onclick = () => editTab(button.value);
for (const button of $("editAll").children) button.onclick = () => {
  if (button === $("editDefault")) editMaps = modeMaps();
  else for (const box of $("editRows").querySelectorAll("input")) editMaps[button.value === "all" ? "add" : "delete"](box.value);
  editList();
  editCheck();
};
$("editMake").onclick = () => {
  for (const key of CREATE_PASSWORDS) editInput(key).value = newPassword();
  editCheck();
};
// Enter in the search is not "Save".
$("editSearch").onkeydown = ev => { if (ev.key === "Enter") ev.preventDefault(); };
$("editClose").onclick = $("editCancel").onclick = () => editView.close();
$("editRestart").onclick = () => {
  editView.close();
  controlServer(latest.servers.find(s => s.port === edited.port), "restart");
};
$("editForm").onsubmit = async ev => {
  ev.preventDefault();
  const form = editCheck();
  if (!form || editAsked) return;
  editAsked = {request:newPassword(), time:Date.now()};
  show("editNote", "");
  editCheck();
  try {
    const res = await command("server", "settings " + edited.port + " " + JSON.stringify({...form, request:editAsked.request}));
    if (!res.ok) throw Error(res.status);
  } catch {
    editAsked = null;
    show("editNote", tr("Служба управления не ответила"));
    editCheck();
  }
  refresh();
};
// Nothing typed here stays in the page.
editView.onclose = () => { for (const key of ["join", ...CREATE_PASSWORDS]) editInput(key).value = ""; };
