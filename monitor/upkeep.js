"use strict";
/* New versions of the project and backups. The service on the host makes both: during an update
   it restarts itself and the panel, so the page waits for them and then loads itself again. */
const upkeepView = $("upkeep");
const UPKEEP_STEPS = {backup:tr("резервная копия"), fetch:tr("загрузка новой версии"), image:tr("загрузка нового образа игры"), build:tr("сборка панели"),
  control:tr("запуск службы управления"), panel:tr("запуск панели"), back:tr("возврат прежней версии")};
// The state from the service, the version of the page and the request without an answer yet: {request, action, time}.
let upkeepKnown = null, upkeepBuild = null, upkeepAsked = null, upkeepShown = "";

const upkeepDay = time => new Date(time * 1000).toLocaleDateString(LOCALE, {day:"numeric", month:"long", year:"numeric"});
const upkeepName = ({time, commit}) => upkeepDay(time) + " (" + commit.slice(0, 7) + ")";
const upkeepProgress = ({action, step}) => action === "check" ? tr("Проверяется…") : action === "backup" ? tr("Копия делается…") :
  tr("Обновляется: ") + (UPKEEP_STEPS[step] || tr("начало")) + "…";

function upkeepNote(id, text, warn = true) {
  show(id, text);
  $(id).className = warn ? "warn" : "";
}

function upkeepResult({end, error, back, after}) {
  if (!error) return tr("Обновлено ") + stamp(end) + ". " + tr("Новые плагины и настройки режимов заработают после перезапуска игровых серверов.");
  return tr("Обновить не получилось, ") + stamp(end) + ": " + error + (back ? tr(". Прежняя версия вернулась и работает.") :
    after ? tr(". Прежняя версия не вернулась, выполните на хосте: ") + "journalctl -u qlds-update" : tr(". Ничего не изменилось."));
}

function upkeepDraw() {
  const {present, latest:fresh, available, checked, count, changes, obstacle, error, automatic, last, backups} = upkeepKnown;
  const busy = latest.upkeep?.busy, waiting = !!busy || !!upkeepAsked;
  show("upkeepPresent", present ? tr("Установлена версия от ") + upkeepName(present) + "." : "");
  show("upkeepLatest", !available ? tr("Папка проекта не связана с веткой в Git, поэтому обновить её отсюда нельзя.") :
    count ? tr("Есть новая версия от ") + upkeepName(fresh) + tr(". Изменений: ") + count + "." :
    checked ? tr("Новых версий нет, проверено ") + stamp(checked) + "." : tr("Новые версии ещё не проверялись."));
  $("upkeepLatest").className = count ? "news" : "";
  show("upkeepAuto", !available ? "" : automatic ? tr("Проверка идёт сама раз в сутки.") : tr("Проверка раз в сутки выключена в .env, UPDATE_CHECK=0."));
  $("upkeepChanges").replaceChildren(...changes.map(text => node("li", text)), ...(count > changes.length ? [node("li", "…")] : []));
  $("upkeepChanges").hidden = !count;
  show("upkeepObstacle", obstacle ? tr("Обновить кнопкой нельзя: ") + obstacle : "");
  show("upkeepLast", last && !busy ? upkeepResult(last) : "");
  $("upkeepLast").className = last?.error ? "warn" : "";
  $("upkeepUpdate").hidden = !count;
  $("upkeepUpdate").disabled = waiting || !!obstacle;
  $("upkeepCheck").disabled = waiting || !available;
  $("upkeepBackup").disabled = waiting;
  if (error && !waiting) upkeepNote("upkeepNote", tr("Проверить не получилось: ") + error);
  // Redrawn only after a change, to keep the focus.
  const shown = JSON.stringify(backups);
  if (shown === upkeepShown) return;
  upkeepShown = shown;
  $("upkeepRows").replaceChildren(...backups.map(({name, size, time}) => {
    const line = node("div", ""), text = node("div", ""), link = node("a", tr("Скачать"));
    text.append(node("b", stamp(time)), node("span", volume(size / 1e6)));
    link.href = "/backup?" + name;
    link.download = name;
    link.setAttribute("aria-label", tr("Скачать копию от ") + stamp(time));
    line.append(text, link);
    return line;
  }));
  if (!backups.length) $("upkeepRows").append(node("p", tr("Копий ещё нет.")));
}

async function upkeepLoad() {
  const res = await fetch("/upkeep", {signal:AbortSignal.timeout(5000)});
  if (!res.ok) throw Error(res.status);
  upkeepKnown = await res.json();
  upkeepDraw();
}

async function openUpkeep() {
  upkeepShown = "";
  upkeepAsked = null;
  try {
    await upkeepLoad();
  } catch {
    return alert(tr("Служба управления не ответила"));
  }
  if (!upkeepKnown.error) upkeepNote("upkeepNote", "");
  upkeepNote("upkeepSaved", "");
  upkeepView.showModal();
  upkeepState(latest);
}

async function askUpkeep(action) {
  upkeepAsked = {request:newPassword(), action, time:Date.now()};
  upkeepNote("upkeepNote", "");
  upkeepNote("upkeepSaved", "");
  upkeepDraw();
  try {
    const res = await command("server", "upkeep " + JSON.stringify({[action]:true, request:upkeepAsked.request}));
    if (!res.ok) throw Error(res.status);
  } catch {
    upkeepNote(action === "backup" ? "upkeepSaved" : "upkeepNote", tr("Служба управления не ответила"));
    upkeepAsked = null;
    upkeepDraw();
  }
  refresh();
}

function upkeepState(data) {
  const state = data.upkeep;
  $("upkeepLine").hidden = !state;
  $("upkeepNew").hidden = !state?.count && state?.busy?.action !== "update";
  show("upkeepNew", state?.busy?.action === "update" ? tr("Обновляется…") : tr("Есть обновление"));
  // The panel is another one now, this page has the old scripts. A form that is open is not lost.
  upkeepBuild ??= data.build;
  if (upkeepBuild !== data.build && !document.querySelector("dialog[open]:not(#upkeep)")) {
    if (upkeepView.open) sessionStorage.setItem("upkeep", "open");
    return location.reload();
  }
  if (state && sessionStorage.getItem("upkeep")) {
    sessionStorage.removeItem("upkeep");
    return openUpkeep();
  }
  // Without the service for a while: it restarts too.
  if (!upkeepView.open || !state) return;
  const {busy, answer} = state;
  if (busy) upkeepNote(busy.action === "backup" ? "upkeepSaved" : "upkeepNote", upkeepProgress(busy), false);
  if (upkeepAsked && answer?.request === upkeepAsked.request) {
    const {action} = upkeepAsked, id = action === "backup" ? "upkeepSaved" : "upkeepNote";
    upkeepAsked = null;
    if (answer.error) upkeepNote(id, tr("Не получилось: ") + answer.error);
    else if (action !== "update") upkeepNote(id, action === "backup" ? tr("Копия готова, скачайте её") : tr("Проверено"), false);
  } else if (upkeepAsked && !busy && Date.now() - upkeepAsked.time > 15000) {
    upkeepNote(upkeepAsked.action === "backup" ? "upkeepSaved" : "upkeepNote", tr("Служба управления не ответила"));
    upkeepAsked = null;
  } else if (!busy && !upkeepAsked && $("upkeepNote").textContent.startsWith(tr("Обновляется: "))) upkeepNote("upkeepNote", "");
  upkeepLoad().catch(() => {});
}

$("upkeepOpen").onclick = $("upkeepNew").onclick = openUpkeep;
$("upkeepClose").onclick = () => upkeepView.close();
$("upkeepCheck").onclick = () => askUpkeep("check");
$("upkeepBackup").onclick = () => askUpkeep("backup");
$("upkeepUpdate").onclick = () => {
  if (confirm(tr("Обновить проект? Панель ненадолго пропадёт и откроется снова сама. Игровые серверы продолжат работать."))) askUpkeep("update");
};
