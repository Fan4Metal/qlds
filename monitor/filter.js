"use strict";
/* Settings of the XDP filter. The panel only asks: the filter checks every value,
   changes its own config and shows the result in its next snapshot. */
const filterView = $("filter");
// Key, name in the form, name in the journal, unit.
const FILTER_FIELDS = [
  ["global_mbps_limit", tr("Общий трафик, Мбит/с"), tr("общий порог"), tr(" Мбит/с")],
  ["global_pps_limit", tr("Общий трафик, PPS"), tr("общий порог"), " PPS"],
  ["smart_ban_min_mbps", tr("Трафик адреса, Мбит/с"), tr("порог адреса"), tr(" Мбит/с")],
  ["smart_ban_min_pps", tr("Трафик адреса, PPS"), tr("порог адреса"), " PPS"],
  ["smart_ban_min_ticks", tr("Замеров до бана"), tr("замеров до бана"), ""],
  ["ban_seconds", tr("Срок бана, секунд"), tr("срок бана"), tr(" с")]];
const FILTER_PAIRS = [["global_mbps_limit", "global_pps_limit"], ["smart_ban_min_mbps", "smart_ban_min_pps"]];
const CAN_BE_OFF = FILTER_PAIRS.flat();
// Changed on the host only, but the journal names them as well.
const FILTER_OTHER = [["smart_ban_urgent_factor", "", tr("множитель срочного бана"), ""],
  ["smart_global_enabled", "", tr("бан по общему трафику"), ""]];
const filterInputs = new Map();
// What was asked for and when, until the filter confirms it.
let filterAsked = null;

for (const [key, title] of FILTER_FIELDS) {
  const label = node("label", ""), input = document.createElement("input"), hint = node("small", "");
  input.inputMode = "decimal";
  input.autocomplete = "off";
  input.oninput = filterCheck;
  label.append(node("span", title), input, hint);
  $("filterFields").append(label);
  filterInputs.set(key, {input, hint, shown:""});
}

const filterNumber = text => /^\d+([.,]\d+)?$/.test(text.trim()) ? +text.trim().replace(",", ".") : NaN;

function exactTime(seconds) {
  const parts = [[86400, tr(" д")], [3600, tr(" ч")], [60, tr(" мин")], [1, tr(" с")]].flatMap(([unit, name]) => {
    const n = Math.floor(seconds / unit);
    seconds -= n * unit;
    return n ? [n + name] : [];
  });
  return parts.join(" ");
}

// Values that differ from those in force, or null while the form has a mistake.
function filterCheck() {
  const xdp = latest?.xdp;
  if (!xdp?.settings) return null;
  const values = {}, changes = {};
  let valid = true;
  for (const [key] of FILTER_FIELDS) {
    const {input, hint} = filterInputs.get(key), current = xdp.settings[key], [low, high] = xdp.limits[key];
    const value = filterNumber(input.value), off = CAN_BE_OFF.includes(key);
    const whole = key === "ban_seconds" || key === "smart_ban_min_ticks";
    // A value set on the host may be outside the limits, it is fine until touched.
    const good = value === current || (value >= low && value <= high && (!whole || Number.isInteger(value))) || (off && value === 0);
    values[key] = value;
    if (value !== current) changes[key] = value;
    valid &&= good;
    hint.textContent = !good ? (whole ? tr("Целое от ") : tr("От ")) + fmt(low, 2) + tr(" до ") + fmt(high) + (off ? tr(" или 0") : "") :
      value === 0 ? (key === "ban_seconds" ? tr("Бессрочно") : tr("Не учитывается")) :
      key === "ban_seconds" && value >= 60 ? exactTime(value) : "";
    hint.className = good ? "" : "warn";
    input.setAttribute("aria-invalid", String(!good));
  }
  for (const pair of FILTER_PAIRS) if (pair.every(key => values[key] === 0) && pair.some(key => key in changes)) {
    valid = false;
    const {hint} = filterInputs.get(pair[1]);
    hint.textContent = tr("Один из двух порогов должен быть больше 0");
    hint.className = "warn";
  }
  const factor = xdp.settings.smart_ban_urgent_factor;
  const urgent = [[values.global_mbps_limit, tr(" Мбит/с")], [values.global_pps_limit, " PPS"]]
    .filter(([value]) => value > 0).map(([value, unit]) => fmt(value * factor, 1, unit));
  show("filterUrgent", factor && urgent.length && valid ?
    tr("При общем трафике от ") + urgent.join(tr(" или ")) + tr(" бан ставится после первого же замера.") : "");
  const count = Object.keys(changes).length;
  $("filterSave").disabled = !xdp.config || !valid || !count || !!filterAsked;
  $("filterReset").disabled = !count || !!filterAsked;
  return valid && count ? changes : null;
}

function filterNote(text, warn = false, id = "filterNote") {
  show(id, text);
  $(id).className = warn ? "warn" : "";
}

const filterLog = () => tr("Причина в журнале фильтра: journalctl -u xdp-rate-limit@") + latest.iface;

function filterState(data) {
  const xdp = data.xdp, left = xdp?.paused_until ? Math.max(0, xdp.paused_until - data.time) : null;
  $("filterOpen").hidden = !xdp?.settings;
  $("paused").hidden = left == null;
  if (left != null) show("pausedLeft", tr("ещё ") + timeLeft(left));
  if (!filterView.open) return;
  if (!xdp?.settings) {
    filterNote(tr("Нет свежих данных фильтра"), true);
    $("filterSave").disabled = true;
    for (const button of [...$("filterPause").children, $("clearBans")]) button.disabled = true;
    return;
  }
  if (filterAsked) {
    const {changes, pause, clear, time, place} = filterAsked;
    const done = clear ? !!xdp.cleared && xdp.cleared[0] !== filterAsked.before :
      changes ? Object.keys(changes).every(key => xdp.settings[key] === changes[key]) :
      pause ? xdp.paused_until != null && xdp.paused_until !== filterAsked.before : xdp.paused_until == null;
    if (done) {
      filterAsked = null;
      filterNote(clear ? tr("Снято банов: ") + fmt(xdp.cleared[1]) : changes ? tr("Применено") : "", false, place);
    } else if (Date.now() - time > 8000) {
      filterAsked = null;
      filterNote(tr("Фильтр не выполнил запрос. ") + filterLog(), true, place);
    }
  } else if ($("filterNote").textContent === tr("Нет свежих данных фильтра")) filterNote("");
  for (const [key] of FILTER_FIELDS) {
    const field = filterInputs.get(key), current = String(xdp.settings[key]).replace(".", LANG === "ru" ? "," : ".");
    // Keep what is being typed.
    if (field.input.value === field.shown || filterNumber(field.input.value) === xdp.settings[key]) field.input.value = current;
    field.shown = current;
    field.input.disabled = !xdp.config;
  }
  show("filterMode", !xdp.config ? tr("Только просмотр. Чтобы менять параметры отсюда, задайте на сервере \"monitor_config\": true в /etc/xdp-rate-limit/config.json.") :
    xdp.dry_run ? tr("Фильтр в режиме симуляции (dry_run), баны не действуют.") :
    !xdp.settings.smart_global_enabled ? tr("Бан по общему трафику выключен на сервере (smart_global_enabled), эти пороги не действуют.") : "");
  show("filterPaused", left == null ? "" : tr("Защита приостановлена, осталось ") + timeLeft(left));
  for (const button of $("filterPause").children) {
    button.disabled = !xdp.config || !!filterAsked;
    if (button.value === "0") button.hidden = left == null;
  }
  show("clearMode", !xdp.unban ? tr("Чтобы снимать баны отсюда, задайте на сервере \"monitor_unban\": true в /etc/xdp-rate-limit/config.json.") :
    !("cleared" in xdp) ? tr("Фильтр на сервере не умеет снимать все баны сразу, обновите xdp-rate-limit-smart.") : "");
  show("clearCount", xdp.bans ? tr("Сейчас забанено адресов: ") + fmt(xdp.bans) : tr("Сейчас активных банов нет"));
  $("clearBans").disabled = !xdp.unban || !("cleared" in xdp) || !xdp.bans || !!filterAsked;
  filterCheck();
}

async function filterSend(path, body, asked, place = "filterNote") {
  filterAsked = {...asked, place, time:Date.now()};
  filterNote(tr("Отправлено, жду ответа фильтра…"), false, place);
  filterState(latest);
  try {
    const res = await command(path, body);
    if (!res.ok) throw Error(res.status);
  } catch {
    filterAsked = null;
    filterNote(tr("Не удалось передать запрос фильтру"), true, place);
    filterState(latest);
  }
  refresh();
}

$("filterOpen").onclick = () => {
  if (!latest) return;
  filterNote("");
  filterNote("", false, "clearNote");
  for (const field of filterInputs.values()) field.input.value = field.shown;
  filterView.showModal();
  filterState(latest);
  openWhite();
};
$("filterClose").onclick = () => filterView.close();
$("filterReset").onclick = () => {
  for (const field of filterInputs.values()) field.input.value = field.shown;
  filterNote("");
  filterCheck();
};
$("filterForm").onsubmit = ev => {
  ev.preventDefault();
  const changes = filterCheck();
  if (changes && !$("filterSave").disabled) filterSend("filter", JSON.stringify(changes), {changes});
};
for (const button of $("filterPause").children) button.onclick = () => {
  const seconds = +button.value;
  if (seconds && !confirm(tr("Приостановить защиту на ") + exactTime(seconds) + tr("? Новые баны ставиться не будут."))) return;
  filterSend("filter", JSON.stringify({pause:seconds}), {pause:seconds, before:latest.xdp?.paused_until});
};
$("clearBans").onclick = () => {
  if (!confirm(tr("Снять все баны? Забанено адресов: ") + fmt(latest.xdp?.bans) +
    tr(". Если идёт атака, её источники снова пройдут, пока фильтр не забанит их заново."))) return;
  filterSend("unban", "all", {clear:true, before:latest.xdp?.cleared?.[0]}, "clearNote");
};

// The filter itself, if the project was installed without it. When it was asked for, until the service starts.
let shieldAsked = 0;

const shieldAlarm = ({shield}) => shield?.busy ? tr("Фильтр устанавливается…") : shield?.on !== false ? tr("Нет свежих данных XDP") :
  shield.stopped ? tr("Фильтр остановлен") : tr("Фильтр не установлен");

function shieldState(data) {
  const {shield} = data, able = !data.xdp && shield?.able && shield.on === false;
  if (shield?.busy || shield?.answer?.time * 1000 > shieldAsked) shieldAsked = 0;
  const lost = shieldAsked && Date.now() - shieldAsked > 15000, busy = shield?.busy || shieldAsked && !lost;
  $("shieldInstall").hidden = !able || !!busy;
  show("shieldInstall", shield?.stopped ? tr("Включить фильтр") : tr("Установить фильтр"));
  const error = able && !busy && (lost ? tr("Служба управления не ответила") : shield.answer?.error);
  show("shieldNote", data.xdp || !shield ? "" : shield.busy ? tr("Обычно это занимает несколько минут, прошло ") + timeLeft(Math.max(0, data.time - shield.busy.time)) :
    busy ? tr("Загрузка…") : error ? tr("Не получилось: ") + error : able ? tr("Без него атаки не отсекаются, а трафик не виден.") : "");
  $("shieldNote").hidden = !$("shieldNote").textContent;
  $("shieldNote").className = error ? "warn" : "";
}

$("shieldInstall").onclick = async () => {
  const people = latest.servers.reduce((sum, s) => sum + (s.online ? s.players.length : 0), 0);
  if (!confirm(tr("Установить фильтр XDP? Он считает входящий трафик и банит источники флуда. На сервер загрузятся программы для его сборки.") + "\n\n" +
    tr("При включении связь может ненадолго прерваться. Если она не вернётся, фильтр отключится сам. Адрес, с которого вы подключены по SSH, попадёт в белый список.") +
    (people ? "\n\n" + tr("Сейчас на серверах людей: ") + people : ""))) return;
  shieldAsked = Date.now();
  shieldState(latest);
  try {
    const res = await command("server", 'shield {"install":true}');
    if (!res.ok) throw Error(res.status);
  } catch {
    shieldAsked = 1;
    shieldState(latest);
  }
  refresh();
};

// A line of the journal about one change, whoever made it.
function describeFilter(e) {
  const changes = JSON.parse(e.reason);
  const value = (v, unit) => v === true ? tr("вкл.") : v === false ? tr("выкл.") : fmt(v, 2, unit);
  const parts = [...FILTER_FIELDS, ...FILTER_OTHER].filter(([key]) => key in changes).map(([key, , name, unit]) =>
    name + " " + value(changes[key][0], "") + " → " + value(changes[key][1], unit));
  if (changes.paused_until) {
    const [before, until] = changes.paused_until;
    parts.push(until ? tr("защита приостановлена до ") + clock(until) :
      tr("защита снова включена") + (before - e.start > 3 ? tr(" досрочно") : ""));
  }
  const text = parts.join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
