"use strict";
/* Player card. nick() makes a button that opens it. The live part follows /api,
   the history comes from /player when the card opens and then every 30 seconds. */
const cardView = $("player");
let cardId = null, cardData = null, cardTimer;
const ratings = new Map();

function nick(name, id) {
  const button = node("button", name || "—", "nick");
  if (id) button.onclick = () => openPlayer(id, name);
  else button.disabled = true;
  return button;
}

// Players last seen before the panel kept Steam IDs have a short local code.
function account(id) {
  if (!/^[0-9]{17}$/.test(id)) return id;
  const link = node("a", id);
  link.href = "https://steamcommunity.com/profiles/" + id;
  link.target = "_blank";
  link.rel = "noreferrer";
  link.title = tr("Профиль Steam");
  return link;
}

function duration(seconds) {
  if (seconds < 60) return fmt(Math.floor(seconds), 0, tr(" с"));
  const hours = Math.floor(seconds / 3600);
  return (hours ? hours + tr(" ч ") : "") + Math.floor(seconds % 3600 / 60) + tr(" мин");
}
const utcDay = (day, options) => new Date(day * 86400000).toLocaleDateString(LOCALE, {timeZone:"UTC", ...options});
const serverName = port => latest?.servers.find(s => s.port === port)?.name || port;

function openPlayer(id, name) {
  cardId = id;
  cardData = null;
  show("playerName", name || "—");
  show("playerNote", tr("Загрузка…"));
  $("playerStats").hidden = true;
  const known = /^[0-9]{17}$/.test(id);
  show("playerId", known ? "Steam ID " + id : tr("Код ") + id);
  $("playerSteam").hidden = $("playerRating").hidden = !known;
  $("playerSteam").href = "https://steamcommunity.com/profiles/" + id;
  $("playerRating").href = "https://qlstats.net/player/" + id;
  $("playerElo").hidden = !known;
  playerRating(id);
  playerNow();
  if (!cardView.open) cardView.showModal();
  cardView.scrollTop = 0;
  loadPlayer();
}

// Elo is asked for by hand: it is a request to another service.
function playerRating(id, state = "") {
  const known = ratings.get(id), text = $("playerModes");
  $("playerAsk").hidden = !!known;
  $("playerAsk").disabled = state === "wait";
  $("playerAsk").textContent = state === "wait" ? tr("Запрашиваю…") : state ? tr("Повторить") : tr("Запросить Elo");
  text.className = state === "failed" ? "warn" : "";
  if (!known) text.textContent = state === "failed" ? tr("QLStats не отвечает") : "";
  else if (!known.modes.length) text.textContent = tr("На QLStats нет рейтинговых игр");
  else text.replaceChildren(...known.modes.map(([mode, elo, games]) => {
    const item = node("span", mode.toUpperCase() + " ");
    item.append(node("b", fmt(elo)), tr(" · игр ") + fmt(games));
    return item;
  }), node("small", tr("Elo по QLStats, ") + clock(known.time)));
}
$("playerAsk").onclick = async () => {
  const id = cardId;
  playerRating(id, "wait");
  let state = "";
  try {
    const res = await fetch("/rating?" + id, {signal: AbortSignal.timeout(10000)});
    if (!res.ok) throw Error(res.status);
    ratings.set(id, await res.json());
    // Asked again after ten minutes, as the server does.
    setTimeout(() => ratings.delete(id), 600000);
  } catch {
    state = "failed";
  }
  if (id === cardId) playerRating(id, state);
};

// The player may be on several servers at once.
function playerNow() {
  if (!cardId || !latest) return;
  const here = latest.servers.filter(s => s.online).flatMap(s =>
    s.players.filter(p => p.steam === cardId).map(p => ({...p, server:s.name})));
  $("playerNow").hidden = !here.length;
  $("playerNow").replaceChildren(...here.map(p => {
    const line = node("div", "");
    const facts = [[tr("Сейчас"), p.server + (p.team === "spectator" ? tr(" · наблюдает") : tr(" · в игре"))],
      [tr("Пинг"), fmt(p.ping, 0, tr(" мс")), p.ping >= HIGH_PING], [tr("IP-адрес"), p.ip || "—"],
      [tr("Город"), p.location || "—"], [tr("Трафик по IP"), fmt(p.kbps, 1, tr(" Кбит/с"))]];
    for (const [title, value, high] of facts) {
      const fact = node("span", title);
      fact.append(node("b", value, high ? "warn" : ""));
      line.append(fact);
    }
    return line;
  }));
  if (cardData) show("playerNote", here.length ? "" : tr("Последний раз в игре ") + stamp(cardData.seen));
}

async function loadPlayer() {
  clearTimeout(cardTimer);
  const id = cardId;
  let failed = false;
  try {
    const res = await fetch("/player?" + id, {signal: AbortSignal.timeout(10000)});
    if (id !== cardId) return;
    if (res.status === 404) {
      if (!cardData) show("playerNote", tr("Истории пока нет: она появляется через полминуты игры. Время зрителей не учитывается."));
    } else {
      if (!res.ok) throw Error(res.status);
      cardData = await res.json();
      if (id !== cardId) return;
      playerHistory(cardData);
      playerNow();
    }
  } catch {
    if (id !== cardId) return;
    failed = true;
    if (!cardData) show("playerNote", tr("Статистика временно недоступна"));
  }
  clearTimeout(cardTimer);
  cardTimer = setTimeout(loadPlayer, failed && !cardData ? 3000 : 30000);
}

function playerHistory(data) {
  $("playerStats").hidden = false;
  if (data.name) show("playerName", data.name);
  const month = data.daily.reduce((n, d) => n + d[1], 0);
  show("playerTime", duration(data.seconds));
  show("playerMonth", tr("за 30 дней ") + duration(month));
  show("playerDays", fmt(data.days));
  show("playerFirst", data.first == null ? "" : tr("с ") + utcDay(data.first));
  show("playerPing", fmt(data.ping, 0, tr(" мс")));
  $("playerPing").className = data.ping >= HIGH_PING ? "warn" : "";
  const count = data.servers.reduce((n, s) => n + s[1], 0);
  show("playerGames", fmt(count));
  show("playerAverage", count ? tr("в среднем ") + duration(data.servers.reduce((n, s) => n + s[2], 0) / count) : "");
  playerDays(data);

  const played = data.servers.reduce((n, s) => n + s[2], 0);
  $("playerServers").replaceChildren();
  for (const [port, games, seconds] of data.servers)
    row("playerServers", [serverName(port), games, duration(seconds), percent(ratio(seconds, played))]);
  if (!data.servers.length) row("playerServers", [tr("Записи о сессиях ещё не накоплены")], true);
  $("playerCities").replaceChildren();
  for (const [city, country, days, seconds, last] of data.cities) {
    const place = [city, country === "??" ? "" : country].filter(Boolean).join(", ") || tr("Неизвестно");
    const line = row("playerCities", [place, days, duration(seconds), utcDay(last)]);
    if (city) line.cells[0].replaceChildren(cityLink(place, cardId));
  }

  $("playerSessions").replaceChildren();
  for (const [start, end, port, seconds, ping] of data.sessions) {
    // Snapshots come every 3 seconds, so a departure is noted around the last of them.
    const left = data.departures.find(([t, p]) => p === port && t > end - 5 && t < end + 15);
    const active = data.time - end < 45 && !left;
    const line = row("playerSessions", [brief(start), serverName(port), duration(seconds), fmt(ping, 0, tr(" мс")),
      active ? tr("Играет") : left ? reasons[left[2]] || reasons.unknown : "—"]);
    if (left && ["timeout", "lost"].includes(left[2])) line.cells[4].classList.add("warn");
  }
  if (!data.sessions.length) row("playerSessions", [tr("Записи о сессиях ещё не накоплены")], true);
  const totals = {};
  for (const [, , reason] of data.departures) totals[reason] = (totals[reason] || 0) + 1;
  show("playerLeft", data.departures.length ? tr("Отключения за 30 дней: ") + Object.entries(totals)
    .sort((a, b) => b[1] - a[1]).map(([reason, n]) => (reasons[reason] || reasons.unknown).toLowerCase() + " " + n).join(" · ") : "");
}

// Hours of every one of the last 30 days, a day is chosen with the pointer or arrows.
let chosenDay = null;
function playerDays(data) {
  const today = Math.floor(data.time / 86400), known = new Map(data.daily.map(d => [d[0], d]));
  const longest = Math.max(3600, ...data.daily.map(d => d[1]));
  show("playerMost", tr("до ") + duration(longest));
  const bars = [];
  for (let day = today - 29; day <= today; day++) {
    const [, seconds = 0, ping] = known.get(day) || [], bar = node("div", ""), fill = node("i", "");
    fill.style.height = seconds ? Math.max(3, 100 * seconds / longest) + "%" : "0";
    bar.dataset.day = day;
    bar.dataset.text = utcDay(day, {day:"numeric", month:"long"}) + ": " +
      (seconds ? duration(seconds) + (ping == null ? "" : tr(" · пинг ") + fmt(ping, 0, tr(" мс"))) : tr("не играл"));
    bar.append(fill);
    bars.push(bar);
  }
  $("playerChart").replaceChildren(...bars);
  $("playerChart").setAttribute("aria-label", tr("Время в игре за 30 дней, играл дней: ") + data.daily.length + tr(". Стрелки выбирают день."));
  show("playerFrom", utcDay(today - 29, {day:"numeric", month:"short"}));
  show("playerTo", utcDay(today, {day:"numeric", month:"short"}));
  chooseDay(chosenDay);
}
function chooseDay(day) {
  chosenDay = day;
  let text = tr("Дни по UTC");
  for (const bar of $("playerChart").children) {
    const chosen = +bar.dataset.day === day;
    bar.classList.toggle("chosen", chosen);
    if (chosen) text = bar.dataset.text;
  }
  show("playerDay", text);
}
$("playerChart").onpointermove = $("playerChart").onpointerdown = ev => {
  const bar = ev.target.closest("[data-day]");
  if (bar) chooseDay(+bar.dataset.day);
};
$("playerChart").onpointerleave = ev => { if (ev.pointerType === "mouse") chooseDay(null); };
$("playerChart").onblur = () => chooseDay(null);
$("playerChart").onkeydown = ev => {
  const step = {ArrowLeft:-1, ArrowRight:1}[ev.key], bars = $("playerChart").children;
  if (!step || !bars.length) return;
  ev.preventDefault();
  const first = +bars[0].dataset.day, last = +bars[bars.length - 1].dataset.day;
  chooseDay(chosenDay == null ? last : Math.min(last, Math.max(first, chosenDay + step)));
};

$("playerClose").onclick = () => cardView.close();
// A click on the backdrop belongs to the dialog itself, inside it to an inner element.
cardView.onclick = ev => { if (ev.target === cardView) cardView.close(); };
cardView.onclose = () => {
  // The event comes late: another card may be open by now.
  if (cardView.open) return;
  cardId = cardData = chosenDay = null;
  clearTimeout(cardTimer);
};
