"use strict";
const $ = id => document.getElementById(id);
const show = (id, value) => { $(id).textContent = value; };
const fmt = (n, digits = 0, unit = "") => n == null ? "—" :
  n.toLocaleString(LOCALE, {maximumFractionDigits: digits}) + unit;
const percent = n => fmt(n, 1, "%");
const clock = t => new Date(t * 1000).toLocaleTimeString(LOCALE);
const stamp = t => new Date(t * 1000).toLocaleString(LOCALE);
// Day and minute, with the year only when it is another one.
const brief = t => new Date(t * 1000).toLocaleString(LOCALE, {day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit",
  ...(new Date(t * 1000).getFullYear() === new Date().getFullYear() ? {} : {year:"numeric"})});
const ratio = (count, total) => total ? 100 * count / total : null;
const size = bytes => bytes < 2**30 ? fmt(bytes / 2**20, 0, tr(" МБ")) : fmt(bytes / 2**30, 1, tr(" ГБ"));
const HIGH_PING = 120;
// Choices kept in this browser.
function saved(key) {
  try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
}
function save(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* Storage is off. */ }
}

function row(id, columns, empty = false) {
  const line = $(id).insertRow();
  for (const text of columns) line.insertCell().textContent = text;
  if (empty) line.cells[0].colSpan = $(id).closest("table").tHead.rows[0].cells.length;
  else dress(line, id);
  return line;
}

// The classes of a column (num, mono, wide) are named once, in its header.
function dress(line, id) {
  const head = $(id).closest("table").tHead.rows[0].cells;
  Array.from(line.cells).forEach((cell, i) => { cell.className = head[i].className; });
}

/* Sorting by the headers of a list. The first click sorts, numbers from the largest,
   the next one reverses, the third returns to the order the list came in. */
function sorting(id, redraw) {
  const buttons = Array.from($(id).querySelectorAll("button"));
  const number = key => buttons.find(b => b.value === key)?.parentElement.classList.contains("num");
  const last = saved(id), kept = last?.key && buttons.some(b => b.value === last.key);
  let order = kept ? {key:last.key, down:!!last.down} : {key:"", down:false};
  function header() {
    for (const button of buttons) {
      if (order.key && button.value === order.key)
        button.parentElement.setAttribute("aria-sort", order.down ? "descending" : "ascending");
      else button.parentElement.removeAttribute("aria-sort");
    }
  }
  $(id).onclick = ev => {
    const key = ev.target.closest("button")?.value;
    if (key == null) return;
    const first = !!number(key);
    if (key !== order.key) order = {key, down:first};
    else if (order.down === first) order = {key, down:!first};
    else order = {key:"", down:false};
    save(id, order);
    header();
    redraw();
  };
  header();
  return list => {
    if (!order.key) return list;
    const sign = order.down ? -1 : 1, digits = number(order.key), none = v => v == null || v === "";
    return [...list].sort((a, b) => {
      const x = a[order.key], y = b[order.key];
      // Missing values stay at the bottom in both directions.
      if (none(x) || none(y)) return none(x) - none(y);
      return sign * (digits ? x - y : String(x).localeCompare(String(y), LANG, {numeric:true}));
    });
  };
}

function node(tag, text, className = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = className;
  return el;
}

// Tabs live in the URL hash, so reload and the back button keep the place.
const tabs = Array.from(document.querySelectorAll("#tabs a"));
let tabShown = null;
function openTab() {
  const current = tabs.find(a => a.hash === location.hash) || tabs[0];
  // Another tab begins at its top. The first one keeps the place of a reload.
  if (tabShown && tabShown !== current) scrollTo(0, 0);
  tabShown = current;
  $("tabs").scrollLeft = current.offsetLeft - 60;
  for (const a of tabs) {
    if (a === current) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
    $("tab-" + a.hash.slice(1)).hidden = a !== current;
  }
  // Canvases have no size while hidden, let them repaint.
  window.dispatchEvent(new Event("resize"));
}
window.addEventListener("hashchange", openTab);

/* Charts. /api brings the live state and the points of short periods every two
   seconds, /history the stored minutes, player counts and marks. All charts show
   the same time: a period that ends now or a window chosen by hand. */
const PERIODS = {"5m":300, "30m":1800, "1h":3600, "24h":86400, "7d":604800, "30d":2592000};
// Seconds between the live points of a period that are still connected.
const GAPS = {"5m":4, "30m":11, "1h":21};
const drawTraffic = timeChart($("traffic"), move, () => controls()), drawOnline = timeChart($("onlineChart"), move);
const drawCpu = timeChart($("cpuChart"), move), drawRam = timeChart($("ramChart"), move);
const color = key => getComputedStyle(document.documentElement).getPropertyValue(key).trim();
// A server keeps its color whoever else is playing.
const SERVER_COLORS = ["--server1", "--server2", "--server3", "--server4", "--server5", "--server6"];
const serverColor = port => SERVER_COLORS[port % SERVER_COLORS.length];
const chosen = saved("charts") || {};
let period = Object.hasOwn(PERIODS, chosen.period) ? chosen.period : "5m";
let metric = chosen.metric === "pps" ? "pps" : "mbps", calm = !!chosen.calm;
let latest, past, pending, historyTimer;
// The window chosen by hand: its length and end, null while it follows the time.
let range = null;
const chartKey = () => (range ? range.span + ":" + range.to : period) + "&" + metric;
function visible() {
  const to = range?.to ?? latest.time;
  return [to - (range?.span ?? PERIODS[period]), to];
}

function move(from, to) {
  if (!latest) return;
  const live = !range;
  if (from == null) range = null;
  else {
    const now = latest.time, longest = PERIODS["30d"], [a, b] = visible();
    const span = Math.min(longest, Math.max(300, to - from));
    if (Math.abs(span - (to - from)) > 1) {
      // At the limit already: do not turn zooming into scrolling.
      if (Math.abs(span - (b - a)) < 1) return;
      to = (from + to + span) / 2;
    }
    to = Math.max(to, now - longest + span);
    range = {span, to: to >= now ? null : to};
  }
  controls();
  plot();
  clearTimeout(historyTimer);
  if (range) historyTimer = setTimeout(loadHistory, 200);
  else if (!live) {
    refresh();
    loadHistory();
  }
}

function controls() {
  for (const button of $("period").children)
    button.setAttribute("aria-pressed", String(!range && button.value === period));
  for (const button of $("window").querySelectorAll("button"))
    button.disabled = button.value === "reset" ? !range : button.value === "later" && range?.to == null;
  for (const button of $("units").children) button.setAttribute("aria-pressed", String(button.value === metric));
  scaleState();
  save("charts", {period, metric, calm});
}

// About how long a window is: "45 мин", "≈ 7,7 ч", "≈ 12 дн".
function about(span) {
  const [unit, name] = span < 5400 ? [60, tr(" мин")] : span < 172800 ? [3600, tr(" ч")] : [86400, tr(" дн")];
  const n = span / unit, digits = unit > 60 && n < 10 ? 1 : 0;
  return (Math.abs(n - n.toFixed(digits)) < .01 ? "" : "≈ ") + fmt(n, digits, name);
}

const spanState = scaleSlider($("span"), () => {
  if (!latest) return null;
  const [from, to] = visible();
  // A window that follows the time keeps its end, another one its middle.
  return {left:PERIODS["30d"], right:PERIODS["5m"], now:to - from, middle:range?.to == null ? null : (from + to) / 2};
}, (span, {middle}) => middle == null ? move(latest.time - span, latest.time) : move(middle - span / 2, middle + span / 2));

const stretchState = scaleSlider($("stretch"), () => {
  const heights = drawTraffic.heights();
  return heights && {left:heights.most, right:heights.least, now:heights.top};
}, top => drawTraffic.stretch(1, top));
function scaleState() {
  const byHand = drawTraffic.stretched(), loud = !!drawTraffic.heights()?.loud;
  // Without attacks on the chart both ways of fitting are the same.
  const apart = calm && loud;
  $("calm").disabled = !loud;
  $("fit").setAttribute("aria-pressed", String(!byHand && !apart));
  $("calm").setAttribute("aria-pressed", String(!byHand && apart));
  spanState(about);
  stretchState(top => tr("до ") + fmt(top, 2, metric === "pps" ? " PPS" : tr(" Мбит/с")));
}

// One line about a yellow mark: when, who, where and why.
function lostEvent(e) {
  const line = node("div", clock(e.start) + " ");
  line.append(e.kind === "gap" ? node("b", tr("Сервер замолчал")) : nick(e.name, e.steam),
    " · " + serverName(e.port) + " · " + describeEvent(e));
  return line;
}

// The colors of the servers on the chart of players.
function serverKeys(shown) {
  const names = shown.map(s => s.name).join();
  if ($("serverKeys").dataset.names === names) return;
  $("serverKeys").dataset.names = names;
  $("serverKeys").replaceChildren(...shown.map(s => {
    const key = node("span", s.name);
    key.style.setProperty("--key", "var(" + s.color + ")");
    return key;
  }));
}

function plot() {
  if (!latest) return;
  const short = !range && PERIODS[period] <= 3600, key = chartKey();
  // The previous data stay on the charts until those of a new window arrive.
  const stored = past?.key === key || (range && past?.metric === metric) ? past : null;
  const ready = short ? latest.key === key : stored;
  const [from, to] = visible();
  const partial = stored && stored.key !== key && (stored.since > from || stored.until < to - 60);
  $("flow").classList.toggle("loading", !ready || !stored || partial);
  const middle = t => Math.min(latest.time, t + stored.step / 2);
  const date = t => new Date(t * 1000).toLocaleDateString(LOCALE, {day:"2-digit", month:"2-digit"});
  const days = !range ? "" : (date(from) !== date(latest.time) || date(to) !== date(latest.time) ?
    " · " + [...new Set([date(from), date(to)])].join(" – ") : "") + " · " + about(to - from);
  const marks = stored?.marks;
  const lost = (marks?.lost || []).map(([start, kind, port, name, reason, players, steam, ping, ping_max, silent]) =>
    ({start, kind, port, name, reason, players, steam, ping, ping_max, silent,
      attack: marks.attacks.some(([a, b]) => a <= start && start <= b + 60)}));

  const unit = metric === "pps" ? " PPS" : tr(" Мбит/с"), digits = metric === "pps" ? 0 : 2;
  // The short periods come from the memory of the panel. What it does not have after
  // a restart is filled with the stored minutes.
  const since = live => live[0]?.[0] ?? Infinity;
  const fill = (old, live) => [...old.filter(p => p[0] < since(live)), ...live];
  const early = live => stored && [since(live), stored.step * 1.6];
  const reach = stored && !(short && since(latest.points) <= from + 60) ? stored.step / 2 : 0, attacks = marks?.attacks;
  const notes = t => (attacks || []).filter(([a, b]) => a - reach <= t && t <= b + reach)
    .map(([a, b, mbps, pps]) => tr("⚠ Атака ") + clock(a) + "–" + clock(b) + tr(", пик ") +
      fmt(metric === "pps" ? pps : mbps, metric === "pps" ? 0 : 1, unit));

  if (ready) {
    const old = (stored?.traffic || []).map(p => [middle(p[0]), p[1], p[2]]);
    const points = short ? fill(old, latest.points.map(p => [p[0], p[2], p[3]])) : old;
    drawTraffic({points, from, to, title:unit.trim() + days, empty:tr("Нет данных XDP"), floor:1,
      series:[{name:tr("пропущено"), color:color("--pass")}, {name:tr("отброшено"), color:color("--drop")}],
      gap: short ? Math.max(GAPS[period], (latest.xdp?.interval || 1) * 3) : stored.step * 1.6,
      early: short && early(latest.points), format: n => fmt(n, digits, unit), limit: latest.limits[metric === "pps" ? 1 : 0],
      attacks, reach, calm, lost, event: lostEvent,
      notes: p => [...(p[2] == null ? [] : [tr("Всего ") + fmt(p[1] + p[2], digits, unit)]), ...notes(p[0])]});
    scaleState();
  }
  if (stored) {
    // Servers that are not running are left out unless somebody played there at that time.
    const gone = new Set(stored.online.flatMap(p => Object.keys(p[2])));
    for (const s of latest.servers) gone.delete(String(s.port));
    const shown = [...latest.servers, ...[...gone].map(port => ({port:+port, name:serverName(+port)}))]
      .sort((a, b) => a.port - b.port).map(s => ({...s, color:serverColor(s.port)})).filter(s => s.online || (s.seen != null && latest.time - s.seen < 300) || stored.online.some(p => p[2][s.port]));
    serverKeys(shown);
    const split = counts => shown.map(s => counts[s.port] || 0);
    const points = stored.online.map(([t, , counts]) => [middle(t), ...split(counts)]);
    const live = latest.servers.filter(s => s.online);
    // Minutes since the last load of the history are not known yet, they are not a gap.
    const gap = stored.step * 1.6, last = points.at(-1)?.[0], unknown = Math.max(0, to - stored.until);
    if (short && live.length) points.push([to, ...split(Object.fromEntries(live.map(s => [s.port, playing(s).length])))]);
    drawOnline({points, from, to, title:tr("Игроки") + days, empty:tr("История ещё не накоплена"), floor:5,
      series: shown.map(s => ({name:s.name, color:color(s.color)})),
      gap: short ? gap + unknown : gap, early: short && last && [last, gap], format:n => fmt(n), attacks,
      notes: p => [tr("Всего ") + p.slice(1).reduce((a, b) => a + b, 0)]});
  }

  // Every second for the shortest period, stored minutes for the others.
  const live = short && period === "5m";
  $("load").classList.toggle("loading", live ? latest.key !== key : !stored || partial);
  if (live ? latest.key === key : stored) {
    const old = (stored?.load || []).map(([t, ...values]) => [middle(t), ...values]);
    const load = live ? fill(old, latest.load) : old;
    const view = {from, to, empty:tr("История ещё не накоплена"), floor:100, lines:true, format:percent,
      gap: live ? 4 : stored.step * 1.6, early: live && early(latest.load), attacks};
    drawCpu({...view, title:"CPU, %" + days, points: load.filter(p => p[1] != null).map(p => p.slice(0, 3)),
      series:[{name:tr("весь сервер"), color:color("--pass")}, {name:tr("самое занятое ядро"), color:color("--core")}]});
    drawRam({...view, title:tr("Память, %") + days, points: load.filter(p => p[3] != null).map(p => [p[0], p[3]]),
      series:[{name:tr("занято"), color:color("--input")}]});
  }
}

async function loadHistory() {
  clearTimeout(historyTimer);
  const key = chartKey();
  let query = key;
  if (range) {
    // Half a window more on both sides, to have what to show while scrolling.
    const [from, to] = visible(), spare = range.span / 2;
    query = Math.floor(from - spare) + "-" + Math.ceil(Math.min(latest.time, to + spare)) + "&" + metric;
  }
  try {
    const res = await fetch("/history?" + query, {signal: AbortSignal.timeout(10000)});
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (key === chartKey()) past = {...data, key, metric};
  } catch {
    // Keep the previous picture, dimmed if it belongs to another period.
  } finally {
    if (key === chartKey()) {
      plot();
      clearTimeout(historyTimer);
      historyTimer = setTimeout(loadHistory, document.hidden ? 120000 : past?.key === key ? 30000 : 3000);
    }
  }
}

/* Servers and players */
const playing = s => s.players.filter(p => p.team !== "spectator");

// An empty server gets time to come back, a silent one with players is a failure.
function serverState(s, now) {
  const control = s.control;
  if (control?.busy) return ["idle", {start:tr("Запускается…"), stop:tr("Останавливается…"), restart:tr("Перезапускается…"), delete:tr("Удаляется…")}[control.busy]];
  if (s.online) {
    const count = playing(s).length;
    if (count) return ["on", tr("В игре ") + count];
    return s.players.length ? ["on", tr("Только зрители")] : ["idle", tr("Пусто")];
  }
  if (control?.stopped) return ["off", control.state === "missing" ? tr("Не запущен") : tr("Остановлен")];
  if (control?.expected) return ["idle", tr("Запускается…")];
  if (s.seen == null) return control?.state ? ["bad", tr("⚠ Запущен, данных нет")] : ["off", tr("Не запущен")];
  const since = now - s.seen < 43200 ? clock(s.seen) : stamp(s.seen);
  if (s.left) return ["bad", tr("⚠ Нет связи с ") + since + tr(" · было ") + s.left];
  return now - s.seen < 300 ? ["idle", tr("Перезапускается")] : ["bad", tr("⚠ Нет данных с ") + since];
}

/* Requests to start, stop or restart a server. The service on the host carries them out,
   its snapshot shows the progress and the result. */
const commands = {start:[tr("Запустить"), tr("запустить")], restart:[tr("Перезапустить"), tr("перезапустить")], stop:[tr("Остановить"), tr("остановить")]};
// What the errors call the requests that have no button on the card.
const verbs = {...Object.fromEntries(Object.entries(commands).map(([action, [, verb]]) => [action, verb])), delete:tr("удалить"), settings:tr("изменить настройки"), workshop:tr("добавить карту Workshop"),
  "geo-on":tr("включить геоблок"), "geo-off":tr("выключить геоблок"), "geo-change":tr("изменить геоблок"), "geo-lists":tr("обновить списки геоблока"),
  "filter-install":tr("установить фильтр XDP"), update:tr("обновить проект"), backup:tr("сделать резервную копию"), reboot:tr("перезагрузить хост")};
const serverAsked = new Map();
// The control service pauses the filter itself, if the filter lets the panel do that.
const downloadNote = () => !latest.xdp?.settings || latest.xdp.paused_until ? "" : latest.xdp.config ?
  tr(" Фильтр XDP на это время встанет на паузу сам.") : tr(" Фильтр XDP забанит источник загрузки, лучше сначала остановить его.");

async function controlServer(s, action, decided = false) {
  const now = latest.servers.find(other => other.port === s.port), people = now.online ? now.players.length : 0;
  // With people there, another dialog asks when.
  if (people && action !== "start" && action !== "delete" && !decided) return openPlan(now, action);
  const question = action === "start" ? now.control?.state === "missing" &&
      tr("Первый запуск может загрузить образ и карты.") + downloadNote() :
    tr("На сервере никого нет.");
  if (action === "delete") {
    const typed = prompt(tr("Сервер исчезнет из панели, его настройки останутся на хосте в instances/deleted. Чтобы удалить, введите его название: ") + s.name);
    if (typed === null) return;
    if (typed.trim() !== s.name) return alert(tr("Название не совпало, сервер не удалён."));
  } else if (question && !decided && !confirm(commands[action][0] + " " + s.name + "? " + question)) return;
  if ($("launch").open) $("launch").close();
  serverAsked.set(s.port, {time:Date.now(), last:now.control?.last?.id});
  cards(latest);
  try {
    const res = await command("server", action + " " + s.port);
    if (!res.ok) throw Error(res.status);
  } catch {
    serverAsked.set(s.port, {failed:true, time:Date.now()});
    cards(latest);
  }
  refresh();
}

const recentError = (s, now) => !!s.control?.last?.error && !s.control.busy && now - s.control.last.end < 600;

/* Servers that are not running are only counted. The dialog behind the button starts them.
   A server that has just been asked to start or failed to do so has its own card. */
const idle = (s, now) => serverState(s, now)[0] === "off" && !serverAsked.has(s.port);
const unused = (s, now) => idle(s, now) && !recentError(s, now);
let launchShown = "";
function launch(data) {
  const list = data.servers.filter(s => idle(s, data.time)), count = list.filter(s => unused(s, data.time)).length;
  $("cardAdd").hidden = !count && !data.new;
  show("cardAdd", data.servers.length ? tr("+ Сервер") : tr("Создать сервер"));
  show("idleCount", count ? tr("Не запущены: ") + count : "");
  if (!$("launch").open) return;
  $("launchNew").hidden = !data.new;
  const lines = list.map(s => ({s, title:serverState(s, data.time)[1], ready:!!s.control?.state, deletable:!!s.control?.deletable, editable:!!s.control?.editable, log:!!s.control?.log}));
  // Redrawn only after a change, to keep the focus.
  const shown = JSON.stringify([lines.map(({s, ...line}) => [s.port, s.name, line]), !!data.new]);
  if (shown === launchShown) return;
  launchShown = shown;
  show("launchNote", !data.new ?
    tr("Чтобы запускать и создавать серверы отсюда, установите или обновите службу управления на хосте: sudo python3 control/control.py install") :
    list.length ? "" : data.servers.length ? tr("Все серверы запущены.") : tr("Серверов ещё нет."));
  $("launchRows").replaceChildren(...lines.map(({s, title, ready, deletable}) => {
    const line = node("div", ""), name = node("div", ""), start = node("button", tr("Запустить"));
    name.append(node("b", s.name), node("span", (s.control && !s.control.state ? tr("Docker недоступен") : title) + tr(" · порт ") + s.port));
    line.append(name);
    if (s.control?.editable) {
      const settings = node("button", tr("Настройки"));
      settings.setAttribute("aria-label", tr("Настройки ") + s.name);
      settings.onclick = () => openEdit(s);
      line.append(settings);
    }
    if (s.control?.log) {
      const log = node("button", tr("Журнал"));
      log.setAttribute("aria-label", tr("Журнал ") + s.name);
      log.onclick = () => openLog(s.port);
      line.append(log);
    }
    if (deletable) {
      const remove = node("button", tr("Удалить"));
      remove.disabled = !ready;
      remove.setAttribute("aria-label", tr("Удалить ") + s.name);
      remove.onclick = () => controlServer(s, "delete");
      line.append(remove);
    }
    start.disabled = !ready;
    start.hidden = !s.control;
    start.setAttribute("aria-label", tr("Запустить ") + s.name);
    start.onclick = () => controlServer(s, "start");
    line.append(start);
    return line;
  }));
}
function openLaunch() {
  launchShown = "";
  $("launch").showModal();
  launch(latest);
}
$("cardAdd").onclick = () => latest.new && !latest.servers.some(s => idle(s, latest.time)) ? openCreate() : openLaunch();
$("launchNew").onclick = () => openCreate();
$("launchClose").onclick = () => $("launch").close();
$("launch").onclick = ev => { if (ev.target === $("launch")) $("launch").close(); };

function serverControls(card, s, now) {
  const control = s.control, asked = serverAsked.get(s.port), [, actions, note] = card.children;
  // Accepted, or finished already.
  if (asked && !asked.failed && (control?.busy || control?.last?.id !== asked.last)) serverAsked.delete(s.port);
  else if (asked && !asked.failed && Date.now() - asked.time > 8000) serverAsked.set(s.port, {failed:true, time:Date.now()});
  else if (asked?.failed && Date.now() - asked.time > 20000) serverAsked.delete(s.port);
  const waiting = serverAsked.has(s.port) && !serverAsked.get(s.port).failed;
  actions.hidden = !control;
  actions.querySelector("[value=settings]").hidden = !control?.editable;
  actions.querySelector("[value=log]").hidden = !control?.log;
  for (const button of [...actions.children].filter(button => button.value in commands)) {
    button.hidden = (button.value === "start") !== !!control?.stopped;
    button.disabled = !control?.state || !!control.busy || waiting;
  }
  const last = control?.last;
  const error = serverAsked.get(s.port)?.failed ? tr("Служба управления не ответила") :
    control && !control.state ? tr("Docker недоступен") :
    recentError(s, now) ? tr("Не удалось ") + verbs[last.action] + ": " + last.error : "";
  note.textContent = error || (control?.changed && !control.busy ? tr("Новые настройки вступят в силу после перезапуска") : "");
  note.classList.toggle("warn", !!error);
}

function cards(data) {
  for (const box of document.querySelectorAll("#cards > [id^=card-]")) {
    if (!data.servers.some(s => box.id === "card-" + s.port)) box.remove();
  }
  for (const s of data.servers) {
    let box = $("card-" + s.port);
    if (!box) {
      box = node("div", "");
      box.id = "card-" + s.port;
      const open = node("button", ""), actions = node("div", "", "card-actions");
      open.onclick = () => {
        $("server").value = s.port;
        players(latest);
        location.hash = "players";
      };
      const settings = node("button", tr("Настройки")), log = node("button", tr("Журнал"));
      settings.value = "settings";
      settings.onclick = () => openEdit(latest.servers.find(other => other.port === s.port));
      log.value = "log";
      log.onclick = () => openLog(s.port);
      for (const [action, [title]] of Object.entries(commands)) {
        const button = node("button", title);
        button.value = action;
        button.onclick = () => controlServer(latest.servers.find(other => other.port === s.port), action);
        actions.append(button);
      }
      actions.append(settings, log);
      const plan = node("div", "", "card-plan"), drop = node("button", tr("Отменить"));
      drop.onclick = () => dropPlan(s.port);
      plan.append(node("span", ""), drop);
      box.append(open, actions, node("div", "", "card-note warn"), plan);
      const next = data.servers.find(other => other.port > s.port && $("card-" + other.port));
      if (next) $("card-" + next.port).before(box);
      else $("cards").append(box);
    }
    const card = box.firstChild, [state, title] = serverState(s, data.time);
    box.className = "card " + state;
    serverControls(box, s, data.time);
    box.lastChild.hidden = !s.plan;
    if (s.plan) box.lastChild.firstChild.textContent = describePlan(s.plan, data.time);
    box.hidden = unused(s, data.time);
    const watching = s.online ? s.players.length - playing(s).length : 0;
    const parts = [node("b", s.name), node("span", title + (watching && watching < s.players.length ? tr(" · зрителей ") + watching : "") +
      (s.online && s.bots ? tr(" · ботов ") + s.bots : ""), "state")];
    if (s.online) {
      const pings = playing(s).map(p => p.ping).filter(n => n > 0 && n < 999);
      const worst = Math.max(...pings);
      const facts = [[tr("Карта"), s.map],
        [tr("Пинг"), pings.length ? fmt(pings.reduce((a, b) => a + b, 0) / pings.length) +
          tr(" · макс. ") + fmt(worst, 0, tr(" мс")) : "—", worst >= HIGH_PING],
        [tr("CPU игры"), percent(s.game_cpu), s.game_cpu >= 95],
        [tr("Сеть, Кбит/с"), "↓ " + fmt(s.rx_kbps) + " ↑ " + fmt(s.tx_kbps)]];
      for (const [name, value, high] of facts) {
        const line = node("span", name, "fact");
        line.append(node("i", value, high ? "warn" : ""));
        parts.push(line);
      }
    }
    card.replaceChildren(...parts);
  }
  launch(data);
}

// Without a column the rows keep the order of the server slots and stay in place.
const sortPlayers = sorting("playerSort", () => latest && players(latest));

// Accounts that are on the servers now, "online" tells when they change.
let onlineNow = new Set();

function players(data) {
  const select = $("server");
  const names = data.servers.map(s => s.port + s.name).join();
  if (select.dataset.names !== names) {
    const chosen = select.value;
    select.dataset.names = names;
    select.replaceChildren(select.options[0], ...data.servers.map(s => new Option(s.name, s.port)));
    select.value = data.servers.some(s => String(s.port) === chosen) ? chosen : "";
  }
  const live = data.servers.filter(s => s.online);
  const active = live.reduce((n, s) => n + playing(s).length, 0);
  const everyone = live.reduce((n, s) => n + s.players.length, 0);
  show("online", live.length ? everyone : "—");
  show("spec", live.length ? tr("из них зрителей: ") + (everyone - active) : data.servers.length ? tr("Серверы недоступны") : tr("Серверов ещё нет."));
  const chosen = live.filter(s => !select.value || s.port === +select.value);
  const list = chosen.flatMap(s => s.players.map(p => ({...p, server:s.name})));
  show("hereCount", list.length || "");
  playerTable(sortPlayers(list), chosen.length ? tr("Нет игроков") : tr("Нет свежих данных minqlx"));
  const here = new Set(live.flatMap(s => s.players.map(p => p.steam)));
  if (here.size !== onlineNow.size || [...here].some(id => !onlineNow.has(id))) {
    onlineNow = here;
    document.dispatchEvent(new Event("online"));
  }
  show("detail", data.geo ? "" : tr("База GeoIP не подключена, города неизвестны."));
}

// Rows are kept and updated in place, like those of the bans: they have a button.
const playerRows = new Map();
function playerTable(list, empty) {
  const body = $("players"), keys = list.map(p => p.server + " " + p.steam);
  for (const line of [...body.rows]) if (!keys.includes(line.dataset.key)) {
    line.remove();
    playerRows.delete(line.dataset.key);
  }
  list.forEach((p, i) => {
    let line = playerRows.get(keys[i]);
    if (!line) {
      line = document.createElement("tr");
      line.dataset.key = keys[i];
      for (let n = 0; n < 8; n++) line.insertCell();
      dress(line, "players");
      line.cells[1].append(nick(p.name, p.steam), node("span", ""));
      line.cells[4].append(account(p.steam));
      playerRows.set(keys[i], line);
    }
    if (body.rows[i] !== line) body.insertBefore(line, body.rows[i] || null);
    const [button, note] = line.cells[1].children;
    if (button.textContent !== p.name) button.replaceWith(nick(p.name, p.steam));
    note.textContent = p.team === "spectator" ? tr(" (зритель)") : "";
    const cells = [i + 1, null, p.server, p.ip || "—", null, p.location || "—", fmt(p.ping, 0, tr(" мс")), fmt(p.kbps, 1)];
    cells.forEach((text, n) => { if (text != null && line.cells[n].textContent !== String(text)) line.cells[n].textContent = text; });
    line.cells[6].classList.toggle("warn", p.ping >= HIGH_PING);
  });
  if (!list.length) row("players", [empty], true);
}

// An empty server has seconds without a single packet: the last size stays then.
let packetSize = null;
function render(data) {
  const first = !latest;
  latest = data;
  // The journal may have come before the names of the servers.
  if (first) loadEvents();
  $("status").replaceChildren(node("span", tr("Обновлено ")), clock(data.time));
  $("status").className = "";
  const s = data.xdp;
  const total = s?.drop ? s.pass.map((v, i) => v + s.drop[i]) : null;
  for (const [id, rate] of [["input", total], ["pass", s?.pass], ["drop", s?.drop]]) {
    // Three significant digits: the tile must not jump during an attack.
    const n = rate?.[0], digits = n >= 100 ? 0 : n >= 10 ? 1 : 2;
    $(id).replaceChildren(fmt(n, digits), ...(n == null ? [] : [node("small", tr(" Мбит/с"))]));
    show(id + "Pps", fmt(rate?.[1], 0, " PPS"));
  }
  // Nothing arrived, so nothing was dropped. A dash means that there is no data.
  const share = total && (ratio(s.drop[1], total[1]) ?? 0);
  if (total?.[1]) packetSize = total[0] * 125000 / total[1];
  show("iface", data.iface + (s?.dry_run ? " · DRY RUN" : ""));
  const attack = data.alert?.confirmed;
  show("alarm", !s ? shieldAlarm(data) : attack ? tr("⚠ DDoS-атака") :
    data.alert ? tr("⚠ Всплеск трафика") : !total ? tr("Нет счётчика DROP") : tr("В пределах порогов"));
  $("alarm").className = data.alert || !total ? "warn" : "";
  $("banner").hidden = !attack;
  if (attack) show("bannerText", tr("⚠ DDoS-атака с ") + clock(data.alert.start) + tr(" · пик ") +
    fmt(data.alert.peak_mbps, 1, tr(" Мбит/с")) + ", " + fmt(data.alert.peak_pps, 0, " PPS"));
  const active = data.servers.filter(s => s.online).reduce((n, s) => n + playing(s).length, 0);
  document.title = (attack ? tr("⚠ Атака · ") : active ? active + tr(" в игре · ") : "") + tr("Quake Live · Мониторинг");
  show("ratio", percent(share));
  const bar = document.querySelector("progress");
  bar.value = share || 0;
  bar.className = share == null ? "empty" : "";
  show("banLabel", s?.dry_run ? tr("Баны в симуляции") : tr("Активные баны"));
  const people = s?.banned?.length;
  show("bans", people && people === s.bans ? tr("игроков ") + people : fmt(s?.bans) + (people ? tr(" · игроков ") + people : ""));
  $("bans").classList.toggle("warn", !!people);
  show("size", fmt(total && packetSize, 0, tr(" Б")));
  show("sources", fmt(s?.active_sources) + (s?.scan_limited ? tr(" (лимит)") : ""));
  show("tick", fmt(s?.tick_ms, 2, tr(" мс")));
  show("limits", tr("Атака отмечается от ") + fmt(data.limits[0], 2, tr(" Мбит/с")) + tr(" или ") + fmt(data.limits[1], 0, " PPS"));
  for (const [id, value] of [["cpuHost", data.cpu?.host], ["cpuCore", data.cpu?.core], ["cpuSteal", data.cpu?.steal]]) {
    show(id, percent(value));
    $(id).classList.toggle("warn", value >= 95);
  }
  for (const id of ["ram", "swap"]) {
    const [used, total] = data.memory?.[id] || [], share = ratio(used, total);
    show(id, total ? size(used) + tr(" из ") + size(total) + " · " + percent(share) : "—");
    $(id).classList.toggle("warn", id === "ram" && share >= 90);
  }
  $("swapRow").hidden = !data.memory?.swap[1];
  show("cpuNow", fmt(data.cpu?.host, 0, "%"));
  $("cpuNow").classList.toggle("warn", data.cpu?.host >= 95);
  const memory = ratio(...(data.memory?.ram || []));
  $("hostNote").replaceChildren(tr("ядро ") + fmt(data.cpu?.core, 0, "%") + " · ", node("span", tr("память ") + fmt(memory, 0, "%"), memory >= 90 ? "warn" : ""));
  telegramState(data);
  cards(data);
  createState(data);
  editState(data);
  geoState(data);
  upkeepState(data);
  logState();
  rightsState(data);
  shieldState(data);
  hostState(data);
  players(data);
  banned(data);
  attackNews(data);
  filterState(data);
  sayState(data);
  planState(data);
  playerNow();
  plot();
}

/* Bans of the XDP filter. Rows are updated in place: a table rebuilt every two
   seconds would swallow clicks. */
const banReasons = {"smart-global":tr("Высокий общий трафик"), "direct-per-ip":tr("Лимит на адрес")};
const banRows = new Map(), unbanning = new Map();

function timeLeft(seconds) {
  const hours = Math.floor(seconds / 3600), two = n => String(Math.floor(n)).padStart(2, "0");
  return (hours ? hours + ":" : "") + two(seconds % 3600 / 60) + ":" + two(seconds % 60);
}

// Where the banned addresses are, in numbers and shares.
const regions = new Intl.DisplayNames(LANG, {type:"region"});
const regionName = cc => /^[A-Z]{2}$/.test(cc) ? regions.of(cc) : tr("Неизвестно");
const cityLabel = (cc, city) => city ? city + ", " + cc : cc === "??" ? tr("Неизвестно") : tr("Город неизвестен, ") + cc;
// [name, addresses] of the first of `count` places, the others share the last row.
function originRows(id, list, total, count, others) {
  const shown = list.reduce((sum, [, n]) => sum + n, 0), most = list[0][1];
  $(id).replaceChildren();
  for (const [name, n] of list) {
    const line = row(id, [name, "", fmt(n), percent(ratio(n, total))]), bar = node("i", "");
    bar.style.width = 100 * n / most + "%";
    line.cells[1].append(bar);
  }
  if (shown < total) row(id, [others + ": " + fmt(count - list.length), "", fmt(total - shown), percent(ratio(total - shown, total))]);
}
let originsShown = "";
function origins(data) {
  const from = data.xdp?.origins, total = data.xdp?.bans ?? 0;
  // The table of players tells the cities of their bans already.
  $("origins").hidden = !from?.total || total <= (data.xdp.banned || []).length;
  const key = JSON.stringify([from, total]);
  if ($("origins").hidden || key === originsShown) return;
  originsShown = key;
  originRows("banCountries", from.countries.map(([cc, n]) => [regionName(cc), n]), from.total, from.country_count, tr("Другие страны"));
  originRows("banCities", from.cities.map(([cc, city, n]) => [cityLabel(cc, city), n]), from.total, from.city_count, tr("Другие города"));
  show("originsNote", (from.total < total ? tr("Посчитаны последние ") + fmt(from.total) + tr(" из ") + fmt(total) + ". " : "") +
    tr("Доля от числа адресов. Место определено по базе IP и может быть неточным."));
}

// Only the bans of players are listed, nobody lifts the others.
function banned(data) {
  origins(data);
  const list = data.xdp?.banned || [], total = data.xdp?.bans ?? 0;
  $("banned").hidden = !total;
  $("bannedPlayers").hidden = !list.length;
  show("bannedCount", total);
  const failed = [...unbanning].filter(([ip, asked]) => asked === 0 && list.some(b => b.ip === ip));
  show("bannedNote", failed.length ? tr("Не удалось снять бан: ") + failed.map(([ip]) => ip).join(", ") :
    list.length ? tr("Среди них есть игроки: ") + list.length : tr("Игроков среди них нет"));
  $("bannedNote").className = failed.length ? "warn" : "";
  for (const [ip, line] of banRows) if (!list.some(b => b.ip === ip)) {
    line.remove();
    banRows.delete(ip);
    unbanning.delete(ip);
  }
  list.forEach((ban, i) => {
    let line = banRows.get(ban.ip);
    if (!line) {
      line = document.createElement("tr");
      for (let n = 0; n < 7; n++) line.insertCell();
      dress(line, "bannedRows");
      const button = node("button", tr("Снять бан"));
      button.onclick = () => unban(ban.ip, line.cells[1].textContent);
      line.cells[6].append(button);
      banRows.set(ban.ip, line);
    }
    if ($("bannedRows").rows[i] !== line) $("bannedRows").insertBefore(line, $("bannedRows").rows[i] || null);
    // The filter tells no details of the older bans.
    const cells = [ban.ip, ban.players.join(", "), ban.location || "—", banReasons[ban.reason] || "—",
      ban.mbps == null ? "—" : fmt(ban.mbps, 2, tr(" Мбит/с")) + " · " + fmt(ban.pps, 0, " PPS"),
      ban.until === undefined ? "—" : ban.until === null ? tr("Бессрочно") : timeLeft(Math.max(0, ban.until - data.time))];
    cells.forEach((text, n) => { if (line.cells[n].textContent !== text) line.cells[n].textContent = text; });
    const button = line.cells[6].firstChild, asked = unbanning.get(ban.ip);
    if (asked && Date.now() - asked > 8000) unbanning.set(ban.ip, 0);
    button.hidden = !data.xdp.unban;
    button.disabled = !!unbanning.get(ban.ip);
    button.textContent = button.disabled ? tr("Снимаю…") : tr("Снять бан");
  });
}

// The header proves that the request comes from this page.
const command = (path, body) => fetch("/" + path, {method:"POST", headers:{"X-Panel":path}, body,
  signal: AbortSignal.timeout(5000)});

// The control service answers with a file of its own, null if it does not. The name of the file is that
// of the request. Asked once: a change must not be made twice.
async function askService(kind, form, request) {
  const end = Date.now() + 15000;
  try {
    const res = await command("server", kind + " " + JSON.stringify({...form, request}));
    if (!res.ok) return null;
    while (Date.now() < end) {
      await new Promise(done => setTimeout(done, 250));
      const got = await fetch("/" + kind + "?" + request, {signal:AbortSignal.timeout(5000)});
      const answer = got.ok && await got.json();
      if (answer) return answer;
    }
  } catch { /* As if it had not answered. */ }
  return null;
}

async function unban(ip, names) {
  if (!confirm(tr("Снять бан с ") + ip + " (" + names + ")?")) return;
  unbanning.set(ip, Date.now());
  banned(latest);
  try {
    const res = await command("unban", ip);
    // Gone already is as good as removed, the next refresh shows it.
    if (!res.ok && res.status !== 404) throw Error(res.status);
  } catch {
    unbanning.set(ip, 0);
    banned(latest);
  }
  refresh();
}

/* Events: attacks, CPU load, lost players and silent servers in one list. */
const reasons = {timeout:tr("Тайм-аут"), lost:tr("Потеря соединения"), kick:tr("Исключение"),
  quit:tr("Вышел"), unknown:tr("Причина неизвестна")};
const kinds = {attack:tr("Атака"), cpu:tr("Высокая нагрузка"), gap:tr("Сервер замолчал"), disconnect:tr("Отключение"), unban:tr("Бан снят"),
  filter:tr("Настройка фильтра"), server:tr("Управление")};

// The connection before it broke. A snapshot comes every 3 seconds, a shorter silence means nothing.
function connection(e) {
  if (e.ping == null || !["timeout", "lost"].includes(e.reason)) return "";
  return tr(" · пинг ") + fmt(e.ping, 0, tr(" мс")) + (e.ping_max > e.ping + 10 ? tr(", до ") + fmt(e.ping_max, 0) : "") +
    (e.silent >= 6 ? tr(" · без ответа ") + fmt(e.silent, 0, tr(" с")) : "");
}

// "Бразилия 50%, Индия 20%, другие 30%", or nothing.
function attackPlaces(countries) {
  const list = Object.entries(countries).sort((a, b) => b[1] - a[1]), total = list.reduce((sum, c) => sum + c[1], 0);
  if (!total) return "";
  const rest = list.slice(4).reduce((sum, c) => sum + c[1], 0);
  return [...list.slice(0, 4).map(([cc, n]) => regionName(cc) + " " + fmt(ratio(n, total), 0, "%")),
    ...(rest ? [tr("другие ") + fmt(ratio(rest, total), 0, "%")] : [])].join(", ");
}
function attackOrigins(countries) {
  const places = attackPlaces(countries);
  return places ? [tr("откуда: ") + places] : [];
}

function describeRights(action, ports, first, second) {
  const facts = action === "ban" ? [tr("Забанен: ") + rightsTerm(first), ...(second ? [second] : [])] : action === "unban" ? [tr("Бан снят")] :
    [...(first == null ? [] : [tr("Права minqlx: уровень ") + first]), ...(second == null ? [] : [tr("в самой игре: ") + RIGHTS_ROLES[second]])];
  return [...facts, ...(ports.length > 1 ? [ports.map(serverName).join(", ")] : [])].join(" · ");
}

function describeEvent(e, full) {
  if (e.kind === "attack") {
    const least = e.partial ? "≥ " : "";
    if (!full) return tr("до ") + least + fmt(e.peak_mbps, 0, tr(" Мбит/с")) + (e.active ? " · " + tr("идёт сейчас") : "");
    return [tr("до ") + least + fmt(e.peak_mbps, 1, tr(" Мбит/с")) + tr(" и ") + least + fmt(e.peak_pps, 0, " PPS"),
      tr("пришло ") + least + volume(e.megabytes),
      tr("отброшено ") + (e.partial ? "—" : percent(ratio(e.dropped, e.packets))),
      tr("пропускались до ") + fmt(e.sources) + tr(" IP одновременно"), tr("выдано банов ") + fmt(e.bans) + (e.dry_run ? tr(" (симуляция)") : ""),
      ...attackOrigins(e.countries || {}),
      ...(e.active ? [tr("идёт сейчас")] : e.interrupted ? [tr("наблюдение прервано")] : [])].join(" · ");
  }
  if (e.kind === "unban") return e.reason ? tr("Все баны сразу, вручную из панели. Адресов: ") + fmt(+e.reason) : tr("Вручную из панели");
  if (e.kind === "filter") return describeFilter(e);
  if (e.kind === "server") {
    const [action, error, ...message] = JSON.parse(e.reason);
    if (action === "say") return describeMessage(...message);
    if (["ban", "unban", "rights"].includes(action)) return describeRights(action, ...message);
    if (action === "crash") return tr("Завершился с ошибкой, Docker запускает его снова");
    return error ? tr("Не удалось ") + verbs[action] + ": " + error :
      {start:tr("Запущен"), stop:tr("Остановлен"), restart:tr("Перезапущен"), create:tr("Создан"), delete:tr("Удалён"), settings:tr("Настройки изменены"), workshop:tr("Карты Workshop изменены"),
        "geo-on":tr("Геоблок включён"), "geo-off":tr("Геоблок выключен"), "geo-change":tr("Геоблок изменён"), "geo-lists":tr("Списки геоблока обновлены"),
        "white-add":tr("Адрес добавлен в белый список фильтра"), "white-remove":tr("Адрес убран из белого списка фильтра"),
        "filter-install":tr("Фильтр XDP установлен"), update:tr("Проект обновлён"), password:tr("Пароль панели изменён"), reboot:tr("Хост перезагружен"), backup:tr("Резервная копия сделана")}[action] + tr(" из панели");
  }
  return (e.kind === "cpu" ? tr("Пик в ") + clock(e.peak_at) : e.kind === "gap" ? tr("Было на сервере ") + e.players :
    (reasons[e.reason] || reasons.unknown) + connection(e)) + (e.attack ? tr(" · совпало с атакой") : "");
}

// The charts around an event, with a line at its beginning.
function showMoment(start, end) {
  location.hash = "overview";
  openTab();
  move(start - 900, Math.max(start, end) + 900);
  for (const follow of timeCharts) follow(start);
  $("charts").scrollIntoView();
}

const dayName = t => new Date(t * 1000).toLocaleDateString(LOCALE, {weekday:"long", day:"numeric", month:"long"});
function eventRow(id, e, full) {
  const server = e.port ? serverName(e.port) : tr("Хост");
  const lasting = e.kind === "attack" || e.kind === "cpu";
  const [action, error] = e.kind === "server" ? JSON.parse(e.reason) : [];
  const cells = ["", action === "crash" ? tr("Сервер упал") : kinds[e.kind], server, e.name || "—", describeEvent(e, full)];
  if (full) cells.push(percent(e.host), percent(e.core), !lasting ? "—" : e.end - e.start < 60 ? fmt(e.end - e.start, 1, tr(" с")) : exactTime(Math.round(e.end - e.start)));
  const line = row(id, cells);
  // The journal names the day above its events, which are ordered by their end.
  const time = node("button", full && dayName(e.start) === dayName(e.end) ? clock(e.start) : brief(e.start), "nick");
  time.title = tr("Показать на графике");
  time.onclick = () => showMoment(e.start, e.end);
  line.cells[0].append(time);
  if (e.steam) line.cells[3].replaceChildren(nick(e.name, e.steam));
  line.classList.toggle("nobody", !e.name);
  if (e.kind === "attack") {
    line.cells[1].classList.add("warn");
    const lost = node("span", tr("потеряли связь ") + fmt(e.lost), e.lost ? "warn" : "");
    lost.title = tr("Тайм-ауты и потери соединения за время атаки и минуту после неё");
    const report = node("button", tr("Отчёт"), "nick");
    report.onclick = () => openAttack(e.start);
    const left = node("span", tr("вышли сами ") + fmt(e.left));
    left.title = tr("За время атаки и минуту после неё. Часть этих игроков ушла бы и без атаки");
    line.cells[4].append(...(full || e.lost ? [" · ", lost] : []), ...(full ? [" · ", left] : []), " · ", report);
  }
  // What somebody did on purpose is only marked if it failed.
  const done = ["unban", "filter", "server"].includes(e.kind);
  if (action === "crash" && latest?.servers.some(s => s.port === e.port && s.control?.log)) {
    const log = node("button", tr("Журнал"), "nick");
    log.onclick = () => openLog(e.port, e.start);
    line.cells[4].append(" · ", log);
  }
  if (done ? error || action === "crash" : e.kind === "gap" || e.attack || ["timeout", "lost"].includes(e.reason)) line.cells[4].classList.add("warn");
  if (full && e.host >= 95) line.cells[5].classList.add("warn");
  if (full && e.core >= 95) line.cells[6].classList.add("warn");
}

async function fetchEvents(query) {
  const res = await fetch("/events?" + query, {signal: AbortSignal.timeout(5000)});
  if (!res.ok) throw Error(res.status);
  return res.json();
}

const journal = {hours:"24", kind:"problems", ...saved("events")};
if (!Array.from($("eventHours").options).some(o => o.value === journal.hours)) journal.hours = "24";
if (!Array.from($("eventKind").children).some(b => b.value === journal.kind)) journal.kind = "all";
$("eventHours").value = journal.hours;
let eventPage = 0, eventTimer, eventRequest = 0;
async function loadEvents() {
  clearTimeout(eventTimer);
  const request = ++eventRequest;
  let delay = 10000;
  try {
    const [recent, data] = await Promise.all([fetchEvents("24&problems&0"),
      fetchEvents([journal.hours, journal.kind, eventPage].join("&"))]);
    if (request !== eventRequest) return;
    $("recent").replaceChildren();
    show("troubleCount", recent.counts.problems || "");
    recent.rows.slice(0, 8).forEach(e => eventRow("recent", e, false));
    if (!recent.rows.length) row("recent", [tr("За сутки проблем не было")], true);
    const c = data.counts;
    const kindCounts = {all:c.total, problems:c.problems, attack:c.attacks, disconnect:c.disconnects,
      cpu:c.cpu, gap:c.gaps, unban:c.unbans, filter:c.filters, server:c.actions};
    for (const button of $("eventKind").children) {
      button.querySelector("b").textContent = fmt(kindCounts[button.value]);
      button.classList.toggle("none", !kindCounts[button.value]);
    }
    show("eventCounts", journal.kind === "disconnect" ? tr("Тайм-аутов среди отключений ") + c.timeouts :
      journal.kind === "cpu" ? tr("Весь CPU на 100% — ") + c.full + tr(" · хотя бы одно ядро на 100% — ") + c.core_full : "");
    $("eventRows").replaceChildren();
    let day = "";
    for (const e of data.rows) {
      if (dayName(e.end) !== day) {
        day = dayName(e.end);
        row("eventRows", [day], true).className = "day";
      }
      eventRow("eventRows", e, true);
    }
    if (!data.rows.length) row("eventRows", [tr("За этот период событий не записано")], true);
    $("eventPages").hidden = !eventPage && !data.more;
    $("eventPrev").disabled = eventPage === 0;
    $("eventNext").disabled = !data.more;
    show("eventPage", eventPage + 1);
  } catch {
    if (request !== eventRequest) return;
    delay = 3000;
    show("eventCounts", tr("Журнал временно недоступен"));
    for (const id of ["recent", "eventRows"]) {
      $(id).replaceChildren();
      row(id, [tr("Журнал временно недоступен")], true);
    }
    $("eventPages").hidden = true;
  } finally {
    if (request === eventRequest) eventTimer = setTimeout(loadEvents, document.hidden ? 60000 : delay);
  }
}
function eventNavigate(page) {
  eventPage = page;
  loadEvents();
}
function eventFilter() {
  for (const button of $("eventKind").children) button.setAttribute("aria-pressed", String(button.value === journal.kind));
  save("events", journal);
}
$("eventHours").onchange = () => {
  journal.hours = $("eventHours").value;
  eventFilter();
  eventNavigate(0);
};
for (const button of $("eventKind").children) button.onclick = () => {
  journal.kind = button.value;
  eventFilter();
  eventNavigate(0);
};
eventFilter();
$("troubleAll").onclick = () => $("eventKind").querySelector("[value=problems]").click();
$("eventPrev").onclick = () => eventNavigate(eventPage - 1);
$("eventNext").onclick = () => eventNavigate(eventPage + 1);

async function refresh() {
  clearTimeout(pending);
  // Seconds are only drawn in the short periods, the last points are enough otherwise.
  const request = ++refresh.id, key = range ? "24h&" + metric : chartKey();
  try {
    const res = await fetch("/api?" + key, {signal: AbortSignal.timeout(5000)});
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (request === refresh.id) render({...data, key});
  } catch {
    if (request !== refresh.id) return;
    show("status", tr("Связь потеряна · ") + (latest ? clock(latest.time) : tr("нет данных")));
    $("status").className = "warn";
  } finally {
    if (request === refresh.id) pending = setTimeout(refresh, document.hidden ? 15000 : 2000);
  }
}
refresh.id = 0;
for (const button of [$("fit"), $("calm")]) {
  button.onclick = () => {
    calm = button.id === "calm" && (!calm || drawTraffic.stretched());
    drawTraffic.stretch();
    plot();
  };
}
for (const id of ["units", "period"]) {
  for (const button of $(id).children) button.onclick = () => {
    if (id === "units") {
      // A height in Mbps means nothing in packets.
      if (metric !== button.value) drawTraffic.stretch();
      metric = button.value;
    } else {
      period = button.value;
      range = null;
    }
    controls();
    plot();
    refresh();
    loadHistory();
  };
}
for (const button of $("window").querySelectorAll("button")) button.onclick = () => {
  if (!latest) return;
  const [from, to] = visible(), span = to - from;
  ({earlier: () => move(from - span / 2, to - span / 2), later: () => move(from + span / 2, to + span / 2), reset: () => move()})[button.value]();
};
controls();
$("server").onchange = () => latest && players(latest);
document.onvisibilitychange = () => {
  refresh();
  if (!document.hidden) {
    loadHistory();
    loadEvents();
  }
};
openTab();
refresh();
loadHistory();
loadEvents();
