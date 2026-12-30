"use strict";
/* The report about one attack: how long, how strong and where from. The page opens it
   from the journal or from the line that appears on the overview once an attack is over. */
const attackView = $("attack");
let attackStart = null, attackTimer;
// The report shows all of the attack, there is nothing to scroll to.
const drawAttack = timeChart($("attackChart"), () => {});
const volume = mb => mb >= 1000 ? fmt(mb / 1000, 1, tr(" ГБ")) : fmt(mb, 0, tr(" МБ"));

function openAttack(start) {
  attackStart = start;
  // An older report does not bring the line about the last attack back.
  save("attackSeen", Math.max(start, saved("attackSeen") || 0));
  if (latest) attackNews(latest);
  show("attackTime", new Date(start * 1000).toLocaleString(LOCALE, {dateStyle:"long", timeStyle:"medium"}));
  show("attackNote", tr("Загрузка…"));
  $("attackBody").hidden = true;
  drawAttack.stretch();
  if (!attackView.open) attackView.showModal();
  attackView.scrollTop = 0;
  loadAttack();
}

async function loadAttack() {
  clearTimeout(attackTimer);
  const start = attackStart;
  let again = 0;
  try {
    const res = await fetch("/attack?" + Math.floor(start), {signal: AbortSignal.timeout(10000)});
    if (start !== attackStart) return;
    if (res.status === 404) return show("attackNote", tr("Запись об этой атаке уже удалена: хранятся последние 100"));
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (start !== attackStart) return;
    attackReport(data);
    if (data.active) again = 3000;
  } catch {
    if (start !== attackStart) return;
    show("attackNote", tr("Отчёт временно недоступен"));
    again = 3000;
  }
  if (again) attackTimer = setTimeout(loadAttack, again);
}

function attackReport(e) {
  const least = e.partial ? "≥ " : "", seconds = Math.max(1, e.end - e.start);
  const day = t => new Date(t * 1000).toDateString();
  show("attackTime", new Date(e.start * 1000).toLocaleString(LOCALE, {dateStyle:"long", timeStyle:"medium"}) + " – " +
    (day(e.start) === day(e.end) ? clock(e.end) : stamp(e.end)));
  show("attackNote", [e.active ? tr("Атака ещё идёт, отчёт обновляется") : "",
    e.interrupted ? tr("Наблюдение прервано: данные фильтра пропали до конца атаки") : "",
    e.dry_run ? tr("Фильтр был в режиме симуляции, трафик не блокировался") : ""].filter(Boolean).join(". "));
  show("attackLong", exactTime(Math.round(seconds)));
  show("attackEnd", e.active ? tr("идёт сейчас") : "");
  show("attackPeak", least + fmt(e.peak_mbps, 1, tr(" Мбит/с")));
  show("attackPps", least + fmt(e.peak_pps, 0, " PPS"));
  show("attackVolume", least + volume(e.megabytes));
  show("attackMean", tr("в среднем ") + least + fmt(e.megabytes * 8 / seconds, 1, tr(" Мбит/с")));
  show("attackDropped", e.partial ? "—" : percent(ratio(e.dropped, e.packets)));
  show("attackPackets", e.partial ? tr("фильтр не считал") : fmt(e.dropped) + tr(" из ") + fmt(e.packets) + tr(" пакетов"));
  // Unknown for an attack recorded before the filter counted these packets apart.
  const bySize = e.partial ? 0 : Math.min(e.oversize || 0, e.dropped);
  show("attackSize", bySize ? tr("Правило размера пакетов остановило ") + fmt(bySize) + tr(" пакетов, ") +
    percent(ratio(bySize, e.dropped)) + tr(" отброшенного. Баны для этого не нужны.") : "");
  const countries = Object.entries(e.countries || {}).sort((a, b) => b[1] - a[1]);
  show("attackBans", fmt(e.bans));
  show("attackPlaces", countries.length ? tr("стран ") + fmt(countries.length) + tr(", городов ") + fmt(e.city_count) :
    !e.bans && ratio(bySize, e.packets) >= 90 ? tr("не понадобились") : "");
  const lost = e.lost.reduce((sum, [, n]) => sum + n, 0), left = e.lost.reduce((sum, [, , n]) => sum + n, 0);
  show("attackLost", fmt(lost));
  $("attackLost").className = lost ? "warn" : "";
  show("attackServers", lost ? e.lost.filter(([, n]) => n).map(([port, n]) => serverName(port) + " " + n).join(", ") : tr("никто"));
  show("attackLeft", tr("вышли сами ") + fmt(left));

  const at = metric === "pps" ? 3 : 1, unit = metric === "pps" ? " PPS" : tr(" Мбит/с"), digits = metric === "pps" ? 0 : 1;
  const points = e.points.map(p => [p[0], p[at], p[at + 1]]);
  drawAttack({points, from: Math.min(e.start, points[0]?.[0] ?? e.start), to: Math.max(e.end, points.at(-1)?.[0] ?? e.end),
    title:unit.trim(), empty:tr("Ход атаки не записан"), floor:1, gap:e.step * 3.5, format: n => fmt(n, digits, unit),
    series:[{name:tr("пропущено"), color:color("--pass")}, {name:tr("отброшено"), color:color("--drop")}],
    limit: latest?.limits[metric === "pps" ? 1 : 0],
    notes: p => p[2] == null ? [] : [tr("Всего ") + fmt(p[1] + p[2], digits, unit)]});
  show("attackCoarse", e.coarse ? tr("Точки — пики минут: посекундный ход этой атаки не записан.") : "");
  const i = e.impact, change = i?.before != null && i.least != null;
  show("attackImpact", [change ? tr("Игроков перед атакой ") + i.before + tr(", наименьшее во время неё ") + i.least : "",
    // Tells how many would have gone anyway.
    e.left_before != null ? tr("За такое же время перед атакой вышли сами ") + fmt(e.left_before) : "",
    i?.cpu != null ? tr("CPU хоста до ") + percent(i.cpu) + tr(", самое занятое ядро до ") + percent(i.core) : ""].filter(Boolean).join(" · "));

  $("attackFrom").hidden = !countries.length;
  show("attackOrigin", countries.length ? tr("Доля от числа забаненных адресов. Место определено по базе IP и может быть неточным.") :
    e.bans ? tr("Страны этой атаки не записаны: она была до обновления панели.") :
    bySize ? tr("Страны неизвестны: они определяются по забаненным адресам, а пакеты отброшены по размеру без банов.") :
    tr("Баны не выдавались, поэтому страны неизвестны."));
  if (countries.length) {
    const total = countries.reduce((sum, [, n]) => sum + n, 0);
    originRows("attackCountries", countries.slice(0, 8).map(([cc, n]) => [regionName(cc), n]), total, countries.length, tr("Другие страны"));
    originRows("attackCities", e.cities.slice(0, 8).map(([cc, city, n]) => [cityLabel(cc, city), n]), total, e.city_count, tr("Другие города"));
  }
  // Drawn hidden, the chart would have no size.
  if ($("attackBody").hidden) {
    $("attackBody").hidden = false;
    drawAttack();
  }
}

/* All attacks of the journal in one table on its tab. The panel keeps the last
   hundred, a page of the journal has 50. */
let attacks = [], attacksTimer, attackOn = false, attacksShown = "";
const sortAttacks = sorting("attackSort", attackTable);
function attackTable() {
  const list = attacks.map(e => ({e, seconds:Math.max(1, e.end - e.start), peak:e.peak_mbps, volume:e.megabytes,
    dropped:e.partial ? null : ratio(e.dropped, e.packets), bans:e.bans, lost:e.lost, left:e.left}));
  $("attackRows").replaceChildren();
  for (const {e, ...a} of sortAttacks(list)) {
    const least = e.partial ? "≥ " : "";
    const line = row("attackRows", ["", exactTime(Math.round(a.seconds)), least + fmt(a.peak, 0, tr(" Мбит/с")), least + volume(a.volume),
      percent(a.dropped), fmt(a.bans), fmt(a.lost), fmt(a.left), attackPlaces(e.countries || {}) || "—", ""]);
    const time = node("button", brief(e.start), "nick"), report = node("button", tr("Отчёт"), "nick");
    time.title = tr("Показать на графике");
    time.onclick = () => showMoment(e.start, e.end);
    report.onclick = () => openAttack(e.start);
    line.cells[0].append(time);
    if (e.active) line.cells[0].append(node("span", " " + tr("идёт сейчас"), "warn"));
    line.cells[6].classList.toggle("warn", a.lost > 0);
    line.cells[9].append(report);
  }
  if (!list.length) row("attackRows", [tr("За 30 дней атак не было")], true);
}
async function loadAttacks() {
  clearTimeout(attacksTimer);
  if ($("tab-attacks").hidden) return;
  let delay = 30000;
  try {
    const first = await fetchEvents("720&attack&0");
    const list = [...first.rows, ...(first.more ? (await fetchEvents("720&attack&1")).rows : [])];
    // Redrawn only after a change, to keep the focus.
    const shown = JSON.stringify(list);
    if (shown !== attacksShown) {
      attacks = list;
      attacksShown = shown;
      attackTable();
    }
    show("attacksCount", attacks.length || "");
    show("attacksNote", attacks.length ? tr("За 30 дней. Потерянных соединений: ") + fmt(attacks.reduce((sum, e) => sum + e.lost, 0)) : "");
    if (attackOn) delay = 3000;
  } catch {
    show("attacksNote", tr("Журнал временно недоступен"));
    delay = 3000;
  }
  clearTimeout(attacksTimer);
  attacksTimer = setTimeout(loadAttacks, document.hidden ? 60000 : delay);
}
window.addEventListener("hashchange", loadAttacks);
loadAttacks();

// One line on the overview after an attack, until it is read or closed.
function attackNews(data) {
  if (attackOn !== !!data.alert?.confirmed) {
    attackOn = !attackOn;
    loadAttacks();
  }
  const e = data.last_attack;
  $("news").hidden = !e || data.alert?.confirmed || (saved("attackSeen") || 0) >= e.start;
  if ($("news").hidden) return;
  show("newsText", [(e.interrupted ? tr("Наблюдение за атакой прервано в ") : tr("Атака закончилась в ")) + clock(e.end),
    tr("длилась ") + exactTime(Math.max(1, Math.round(e.end - e.start))), tr("пик ") + fmt(e.peak_mbps, 1, tr(" Мбит/с")),
    ...attackOrigins(e.countries || {})].join(" · "));
  $("newsOpen").onclick = () => openAttack(e.start);
  $("newsClose").onclick = () => {
    save("attackSeen", e.start);
    $("news").hidden = true;
  };
}

$("attackClose").onclick = () => attackView.close();
$("attackShow").onclick = () => {
  const start = attackStart;
  attackView.close();
  showMoment(start, start);
};
// A click on the backdrop belongs to the dialog itself, inside it to an inner element.
attackView.onclick = ev => { if (ev.target === attackView) attackView.close(); };
attackView.onclose = () => {
  // The event comes late: another report may be open by now.
  if (attackView.open) return;
  attackStart = null;
  clearTimeout(attackTimer);
};
