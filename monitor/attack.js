"use strict";
/* The report about one attack: how long, how strong and where from. The page opens it
   from the journal or from the line that appears on the overview once an attack is over. */
const attackView = $("attack");
let attackStart = null, attackTimer;
// The report shows all of the attack, there is nothing to scroll to.
const drawAttack = timeChart($("attackChart"), () => {});
const volume = mb => mb >= 1000 ? fmt(mb / 1000, 1, " ГБ") : fmt(mb, 0, " МБ");

function openAttack(start) {
  attackStart = start;
  // An older report does not bring the line about the last attack back.
  save("attackSeen", Math.max(start, saved("attackSeen") || 0));
  if (latest) attackNews(latest);
  show("attackTime", new Date(start * 1000).toLocaleString("ru-RU", {dateStyle:"long", timeStyle:"medium"}));
  show("attackNote", "Загрузка…");
  $("attackBody").hidden = true;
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
    if (res.status === 404) return show("attackNote", "Запись об этой атаке уже удалена: хранятся последние 100");
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (start !== attackStart) return;
    attackReport(data);
    if (data.active) again = 3000;
  } catch {
    if (start !== attackStart) return;
    show("attackNote", "Отчёт временно недоступен");
    again = 3000;
  }
  if (again) attackTimer = setTimeout(loadAttack, again);
}

function attackReport(e) {
  const least = e.partial ? "≥ " : "", seconds = Math.max(1, e.end - e.start);
  const day = t => new Date(t * 1000).toDateString();
  show("attackTime", new Date(e.start * 1000).toLocaleString("ru-RU", {dateStyle:"long", timeStyle:"medium"}) + " – " +
    (day(e.start) === day(e.end) ? clock(e.end) : stamp(e.end)));
  show("attackNote", [e.active ? "Атака ещё идёт, отчёт обновляется" : "",
    e.interrupted ? "Наблюдение прервано: данные фильтра пропали до конца атаки" : "",
    e.dry_run ? "Фильтр был в режиме симуляции, трафик не блокировался" : ""].filter(Boolean).join(". "));
  show("attackLong", exactTime(Math.round(seconds)));
  show("attackEnd", e.active ? "идёт сейчас" : "");
  show("attackPeak", least + fmt(e.peak_mbps, 1, " Мбит/с"));
  show("attackPps", least + fmt(e.peak_pps, 0, " PPS"));
  show("attackVolume", least + volume(e.megabytes));
  show("attackMean", "в среднем " + least + fmt(e.megabytes * 8 / seconds, 1, " Мбит/с"));
  show("attackDropped", e.partial ? "—" : percent(ratio(e.dropped, e.packets)));
  show("attackPackets", e.partial ? "фильтр не считал" : fmt(e.dropped) + " из " + fmt(e.packets) + " пакетов");
  const countries = Object.entries(e.countries || {}).sort((a, b) => b[1] - a[1]);
  show("attackBans", fmt(e.bans));
  show("attackPlaces", countries.length ? "стран " + fmt(countries.length) + ", городов " + fmt(e.city_count) : "");
  const lost = e.lost.reduce((sum, [, n]) => sum + n, 0);
  show("attackLost", fmt(lost));
  $("attackLost").className = lost ? "warn" : "";
  show("attackServers", lost ? e.lost.map(([port, n]) => serverName(port) + " " + n).join(", ") : "никто");

  const at = metric === "pps" ? 3 : 1, unit = metric === "pps" ? " PPS" : " Мбит/с", digits = metric === "pps" ? 0 : 1;
  const points = e.points.map(p => [p[0], p[at], p[at + 1]]);
  drawAttack({points, from: Math.min(e.start, points[0]?.[0] ?? e.start), to: Math.max(e.end, points.at(-1)?.[0] ?? e.end),
    title:unit.trim(), empty:"Ход атаки не записан", floor:1, gap:e.step * 3.5, format: n => fmt(n, digits, unit),
    series:[{name:"пропущено", color:color("--pass")}, {name:"отброшено", color:color("--drop")}],
    limit: latest?.limits[metric === "pps" ? 1 : 0],
    notes: p => p[2] == null ? [] : ["Всего " + fmt(p[1] + p[2], digits, unit)]});
  show("attackCoarse", e.coarse ? "Точки — пики минут: посекундный ход этой атаки не записан." : "");
  const i = e.impact, change = i?.before != null && i.least != null;
  show("attackImpact", [change ? "Игроков перед атакой " + i.before + ", наименьшее во время неё " + i.least : "",
    i?.cpu != null ? "CPU хоста до " + percent(i.cpu) + ", самое занятое ядро до " + percent(i.core) : ""].filter(Boolean).join(" · "));

  $("attackFrom").hidden = !countries.length;
  show("attackOrigin", countries.length ? "Доля от числа забаненных адресов. Место определено по базе IP и может быть неточным." :
    e.bans ? "Страны этой атаки не записаны: она была до обновления панели." : "Баны не выдавались, поэтому страны неизвестны.");
  if (countries.length) {
    const total = countries.reduce((sum, [, n]) => sum + n, 0);
    originRows("attackCountries", countries.slice(0, 8).map(([cc, n]) => [regionName(cc), n]), total, countries.length, "Другие страны");
    originRows("attackCities", e.cities.slice(0, 8).map(([cc, city, n]) => [cityLabel(cc, city), n]), total, e.city_count, "Другие города");
  }
  // Drawn hidden, the chart would have no size.
  if ($("attackBody").hidden) {
    $("attackBody").hidden = false;
    drawAttack();
  }
}

// One line on the overview after an attack, until it is read or closed.
function attackNews(data) {
  const e = data.last_attack;
  $("news").hidden = !e || data.alert?.confirmed || (saved("attackSeen") || 0) >= e.start;
  if ($("news").hidden) return;
  show("newsText", [(e.interrupted ? "Наблюдение за атакой прервано в " : "Атака закончилась в ") + clock(e.end),
    "длилась " + exactTime(Math.max(1, Math.round(e.end - e.start))), "пик " + fmt(e.peak_mbps, 1, " Мбит/с"),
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
