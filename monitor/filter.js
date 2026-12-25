"use strict";
/* Settings of the XDP filter. The panel only asks: the filter checks every value,
   changes its own config and shows the result in its next snapshot. */
const filterView = $("filter");
// Key, name in the form, name in the journal, unit.
const FILTER_FIELDS = [
  ["global_mbps_limit", "Общий трафик, Мбит/с", "общий порог", " Мбит/с"],
  ["global_pps_limit", "Общий трафик, PPS", "общий порог", " PPS"],
  ["smart_ban_min_mbps", "Трафик адреса, Мбит/с", "порог адреса", " Мбит/с"],
  ["smart_ban_min_pps", "Трафик адреса, PPS", "порог адреса", " PPS"],
  ["smart_ban_min_ticks", "Замеров до бана", "замеров до бана", ""],
  ["ban_seconds", "Срок бана, секунд", "срок бана", " с"]];
const FILTER_PAIRS = [["global_mbps_limit", "global_pps_limit"], ["smart_ban_min_mbps", "smart_ban_min_pps"]];
const CAN_BE_OFF = FILTER_PAIRS.flat();
// Changed on the host only, but the journal names them as well.
const FILTER_OTHER = [["smart_ban_urgent_factor", "", "множитель срочного бана", ""],
  ["smart_global_enabled", "", "бан по общему трафику", ""]];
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
  const parts = [[86400, " д"], [3600, " ч"], [60, " мин"], [1, " с"]].flatMap(([unit, name]) => {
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
    hint.textContent = !good ? (whole ? "Целое от " : "От ") + fmt(low, 2) + " до " + fmt(high) + (off ? " или 0" : "") :
      value === 0 ? (key === "ban_seconds" ? "Бессрочно" : "Не учитывается") :
      key === "ban_seconds" && value >= 60 ? exactTime(value) : "";
    hint.className = good ? "" : "warn";
    input.setAttribute("aria-invalid", String(!good));
  }
  for (const pair of FILTER_PAIRS) if (pair.every(key => values[key] === 0) && pair.some(key => key in changes)) {
    valid = false;
    const {hint} = filterInputs.get(pair[1]);
    hint.textContent = "Один из двух порогов должен быть больше 0";
    hint.className = "warn";
  }
  const factor = xdp.settings.smart_ban_urgent_factor;
  const urgent = [[values.global_mbps_limit, " Мбит/с"], [values.global_pps_limit, " PPS"]]
    .filter(([value]) => value > 0).map(([value, unit]) => fmt(value * factor, 1, unit));
  show("filterUrgent", factor && urgent.length && valid ?
    "При общем трафике от " + urgent.join(" или ") + " бан ставится после первого же замера." : "");
  const count = Object.keys(changes).length;
  $("filterSave").disabled = !xdp.config || !valid || !count || !!filterAsked;
  $("filterReset").disabled = !count || !!filterAsked;
  return valid && count ? changes : null;
}

function filterNote(text, warn = false) {
  show("filterNote", text);
  $("filterNote").className = warn ? "warn" : "";
}

const filterLog = () => "Причина в журнале фильтра: journalctl -u xdp-rate-limit@" + latest.iface;

function filterState(data) {
  const xdp = data.xdp, left = xdp?.paused_until ? Math.max(0, xdp.paused_until - data.time) : null;
  $("filterOpen").hidden = !xdp?.settings;
  $("paused").hidden = left == null;
  if (left != null) show("pausedLeft", "ещё " + timeLeft(left));
  if (!filterView.open) return;
  if (!xdp?.settings) {
    filterNote("Нет свежих данных фильтра", true);
    $("filterSave").disabled = true;
    for (const button of $("filterPause").children) button.disabled = true;
    return;
  }
  if (filterAsked) {
    const {changes, pause, time} = filterAsked;
    const done = changes ? Object.keys(changes).every(key => xdp.settings[key] === changes[key]) :
      pause ? xdp.paused_until != null && xdp.paused_until !== filterAsked.before : xdp.paused_until == null;
    if (done) {
      filterAsked = null;
      filterNote(changes ? "Применено" : "");
    } else if (Date.now() - time > 8000) {
      filterAsked = null;
      filterNote("Фильтр не выполнил запрос. " + filterLog(), true);
    }
  } else if ($("filterNote").textContent === "Нет свежих данных фильтра") filterNote("");
  for (const [key] of FILTER_FIELDS) {
    const field = filterInputs.get(key), current = String(xdp.settings[key]).replace(".", ",");
    // Keep what is being typed.
    if (field.input.value === field.shown || filterNumber(field.input.value) === xdp.settings[key]) field.input.value = current;
    field.shown = current;
    field.input.disabled = !xdp.config;
  }
  show("filterMode", !xdp.config ? "Только просмотр. Чтобы менять параметры отсюда, задайте на сервере \"monitor_config\": true в /etc/xdp-rate-limit/config.json." :
    xdp.dry_run ? "Фильтр в режиме симуляции (dry_run), баны не действуют." :
    !xdp.settings.smart_global_enabled ? "Бан по общему трафику выключен на сервере (smart_global_enabled), эти пороги не действуют." : "");
  show("filterPaused", left == null ? "" : "Защита приостановлена, осталось " + timeLeft(left));
  for (const button of $("filterPause").children) {
    button.disabled = !xdp.config || !!filterAsked;
    if (button.value === "0") button.hidden = left == null;
  }
  filterCheck();
}

async function filterSend(request, asked) {
  filterAsked = {...asked, time:Date.now()};
  filterNote("Отправлено, жду ответа фильтра…");
  filterState(latest);
  try {
    const res = await command("filter", JSON.stringify(request));
    if (!res.ok) throw Error(res.status);
  } catch {
    filterAsked = null;
    filterNote("Не удалось передать запрос фильтру", true);
    filterState(latest);
  }
  refresh();
}

$("filterOpen").onclick = () => {
  if (!latest) return;
  filterNote("");
  for (const field of filterInputs.values()) field.input.value = field.shown;
  filterView.showModal();
  filterState(latest);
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
  if (changes && !$("filterSave").disabled) filterSend(changes, {changes});
};
for (const button of $("filterPause").children) button.onclick = () => {
  const seconds = +button.value;
  if (seconds && !confirm("Приостановить защиту на " + exactTime(seconds) + "? Новые баны ставиться не будут.")) return;
  filterSend({pause:seconds}, {pause:seconds, before:latest.xdp?.paused_until});
};

// A line of the journal about one change, whoever made it.
function describeFilter(e) {
  const changes = JSON.parse(e.reason);
  const value = (v, unit) => v === true ? "вкл." : v === false ? "выкл." : fmt(v, 2, unit);
  const parts = [...FILTER_FIELDS, ...FILTER_OTHER].filter(([key]) => key in changes).map(([key, , name, unit]) =>
    name + " " + value(changes[key][0], "") + " → " + value(changes[key][1], unit));
  if (changes.paused_until) {
    const [before, until] = changes.paused_until;
    parts.push(until ? "защита приостановлена до " + clock(until) :
      "защита снова включена" + (before - e.start > 3 ? " досрочно" : ""));
  }
  const text = parts.join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
