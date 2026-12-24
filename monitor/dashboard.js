"use strict";
const $ = id => document.getElementById(id);
const show = (id, value) => { $(id).textContent = value; };
const fmt = (n, digits = 0, unit = "") => n == null ? "—" :
  n.toLocaleString("ru-RU", {maximumFractionDigits: digits}) + unit;
const clock = t => new Date(t * 1000).toLocaleTimeString("ru-RU");
const ratio = (count, total) => total ? 100 * count / total : null;
const colors = ["--input", "--pass", "--drop"].map(key =>
  getComputedStyle(document.documentElement).getPropertyValue(key).trim());
let latest, pps = false, hour = false, pending;

function draw(data) {
  const canvas = document.querySelector("canvas");
  const w = canvas.clientWidth, h = canvas.clientHeight, dpr = devicePixelRatio;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.font = "12px Segoe UI, sans-serif";
  const points = data.points;
  const peak = Math.max(1, ...points.map(p => p[1] ?? p[2]));
  const step = 10 ** Math.floor(Math.log10(peak / 5));
  const top = 5 * Math.ceil(peak / (5 * step)) * step;
  const span = hour ? 3600 : 300;
  const left = Math.max(46, ctx.measureText(fmt(top, 2)).width + 20);
  const width = w - left - 36, height = h - 54;
  const x = t => w - 36 - (data.time - t) * width / span;
  const y = n => height + 28 - n * height / top;
  ctx.fillStyle = "#b8c5d1";
  ctx.fillText(pps ? "PPS" : "Мбит/с", 16, 13);
  ctx.strokeStyle = "#2a3540";
  ctx.beginPath();
  ctx.textAlign = "right";
  for (let i = 0; i <= 5; i++) {
    const n = i * top / 5;
    ctx.fillText(fmt(n, 2), left - 8, y(n) + 4);
    ctx.moveTo(left, y(n));
    ctx.lineTo(w - 36, y(n));
  }
  ctx.textAlign = "center";
  const count = Math.max(2, Math.min(10, Math.floor(width / 85)));
  for (let i = 0; i <= count; i++) {
    const t = data.time - span * i / count;
    ctx.fillText(clock(t), x(t), h - 5);
    ctx.moveTo(x(t), 28);
    ctx.lineTo(x(t), y(0));
  }
  ctx.stroke();
  if (!points.length) {
    ctx.fillText("Нет данных XDP", w / 2, h / 2);
    return;
  }
  colors.forEach((color, i) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.fillStyle = color + "24";
    let first, last;
    function finish() {
      if (!last) return;
      ctx.stroke();
      ctx.lineTo(x(last), y(0));
      ctx.lineTo(x(first), y(0));
      ctx.fill();
      last = null;
    }
    for (const point of points) {
      const t = point[0], n = point[i+1];
      if (n == null || t - last > Math.max(hour ? 21 : 4, (data.xdp?.interval || 1) * 3)) finish();
      if (n == null) continue;
      if (!last) {
        ctx.beginPath();
        first = t;
        ctx.moveTo(x(t) - 1, y(n));
      }
      ctx.lineTo(x(t), y(n));
      last = t;
    }
    finish();
  });
}

function row(id, columns, empty = false) {
  const tr = $(id).insertRow();
  for (const text of columns) tr.insertCell().textContent = text;
  if (empty) tr.cells[0].colSpan = 8;
}

function players(data) {
  const list = [], games = $("games"), select = $("server");
  if (select.options.length === 1) {
    for (const s of data.servers) select.add(new Option(s.name, s.port));
  }
  games.replaceChildren();
  $("players").replaceChildren();
  let active = 0, spectators = 0, live = 0;
  for (const s of data.servers) {
    const item = document.createElement("span");
    item.textContent = s.name + " · ";
    if (s.online) {
      live++;
      const spec = s.players.filter(p => p.team === "spectator").length;
      const playing = s.players.length - spec;
      active += playing;
      spectators += spec;
      item.textContent += [s.map, playing + " в игре", spec + " набл.", s.bots + " ботов",
        "↓ " + fmt(s.rx_kbps) + " ↑ " + fmt(s.tx_kbps) + " Кбит/с"].join(" · ");
      if (s.game_cpu != null) item.textContent += " · CPU игры " + percent(s.game_cpu);
      for (const p of s.players) list.push({...p, server:s.name, port:s.port});
    } else item.textContent += "нет данных";
    if (!select.value || +select.value === s.port) games.append(item);
  }
  show("online", live ? active : "—");
  show("spec", live ? "+ " + spectators + " наблюдают" : "Серверы недоступны");
  const visible = list.filter(p => !select.value || p.port === +select.value);
  visible.sort((a,b) => (b.kbps ?? -1) - (a.kbps ?? -1));
  visible.forEach((p,i) => row("players", [i + 1, p.name + (p.team === "spectator" ? " (набл.)" : ""),
    p.server, p.ip || "—", p.steam, p.location || "—", fmt(p.ping,0," мс"), fmt(p.kbps,1)]));
  if (!visible.length) row("players", [data.servers.some(s => s.online && (!select.value ||
    s.port === +select.value)) ? "Нет игроков" : "Нет свежих данных minqlx"], true);
  show("detail", (data.geo ? "" : "База GeoIP не подключена. ") +
    "По IP показан весь пропущенный входящий трафик адреса из топ-128. За общим NAT значения совпадают.");
}

function render(data) {
  latest = data;
  show("status", "Обновлено " + clock(data.time));
  $("status").className = "";
  const s = data.xdp;
  const total = s?.drop ? s.pass.map((v,i) => v + s.drop[i]) : null;
  for (const [id, rate] of [["input", total], ["pass", s?.pass], ["drop", s?.drop]]) {
    show(id, fmt(rate?.[0], 2, " Мбит/с"));
    show(id + "Pps", fmt(rate?.[1], 0, " PPS"));
  }
  const share = total && ratio(s.drop[1], total[1]);
  show("iface", data.iface + (s?.dry_run ? " · DRY RUN" : ""));
  show("alarm", !s ? "Нет свежих данных XDP" : data.alert?.confirmed ? "⚠ Возможная DDoS-атака" :
    data.alert ? "⚠ Всплеск трафика" : !total ? "Нет счётчика DROP" : "В пределах порогов");
  $("alarm").className = data.alert || !total ? "warn" : "";
  show("ratio", fmt(share, 1, "%"));
  const bar = document.querySelector("progress");
  bar.value = share || 0;
  bar.className = share == null ? "empty" : "";
  show("banLabel", s?.dry_run ? "Баны в симуляции" : "Активные баны");
  show("bans", fmt(s?.bans));
  show("size", fmt(total?.[1] ? total[0] * 125000 / total[1] : null, 0, " Б"));
  show("sources", fmt(s?.active_sources) + (s?.scan_limited ? " (лимит)" : ""));
  show("tick", fmt(s?.tick_ms, 2, " мс"));
  show("limits", "Пороги " + fmt(data.limits[0], 2, " Мбит/с") + " или " + fmt(data.limits[1], 0, " PPS"));
  for (const [id,value] of [["cpuHost",data.cpu?.host],["cpuCore",data.cpu?.core],["cpuSteal",data.cpu?.steal]]) {
    show(id, percent(value));
    $(id).classList.toggle("warn",value >= 95);
  }
  players(data);
  draw(data);
  $("events").replaceChildren();
  const events = data.alert?.confirmed ? [data.alert, ...data.events] : data.events;
  for (const e of events) {
    const stamp = new Date(e.start * 1000).toLocaleString("ru-RU");
    row("events", [stamp, fmt(e.end - e.start, 0, " с") +
      (e === data.alert ? " · идёт" : e.interrupted ? " · обрыв" : ""),
      (e.partial ? "≥ " : "") + fmt(e.peak_mbps, 2), (e.partial ? "≥ " : "") + fmt(e.peak_pps), (e.partial ? "≥ " : "") + fmt(e.megabytes, 2),
      fmt(e.sources), fmt(e.bans) + (e.dry_run ? " (*)" : ""),
      e.partial ? "—" : fmt(ratio(e.dropped, e.packets), 1, "%")]);
  }
  if (!events.length) row("events", ["Нет зарегистрированных инцидентов"], true);
}

let healthPage = 0, healthTimer, healthRequest = 0;
const reasons = {timeout:"Тайм-аут", lost:"Потеря соединения", kick:"Исключение",
  quit:"Отключение клиента", unknown:"Причина неизвестна"};
const percent = n => fmt(n, 1, "%");

function renderHealth(data) {
  const c = data.counts;
  show("healthCounts", "За период · отключений " + c.disconnects + " · тайм-аутов " +
    c.timeouts + " · весь CPU на 100% — " + c.full + " · хотя бы одно ядро на 100% — " + c.core_full);
  $("healthRows").replaceChildren();
  for (const e of data.rows) {
    const cpu = e.kind === "cpu", gap = e.kind === "gap";
    const server = latest?.servers.find(s => s.port === e.port);
    const kind = cpu ? "Высокая нагрузка" : gap ? "Нет данных minqlx" : "Отключение";
    const detail = cpu ? "Пик в " + clock(e.peak_at) : gap ? "Было на сервере " + e.players :
      reasons[e.reason] || reasons.unknown;
    row("healthRows", [new Date(e.start*1000).toLocaleString("ru-RU"),kind,
      server?.name || e.port || "Хост", e.name || "—",detail,percent(e.host),percent(e.core),
      cpu ? fmt(e.end-e.start,1," с") : "—"]);
    const cells = $("healthRows").lastElementChild.cells;
    if (e.host >= 95) cells[5].className = "warn";
    if (e.core >= 95) cells[6].className = "warn";
    if (gap || ["timeout","lost"].includes(e.reason)) cells[4].className = "warn";
  }
  if (!data.rows.length) row("healthRows", ["За этот период событий не записано"], true);
  $("healthPages").hidden = !healthPage && !data.more;
  $("healthPrev").disabled = healthPage === 0;
  $("healthNext").disabled = !data.more;
  show("healthPage", healthPage+1);
}

async function loadHealth() {
  clearTimeout(healthTimer);
  const request = ++healthRequest;
  try {
    const url = "/health?" + [$("healthHours").value, $("healthKind").value, healthPage].join("&");
    const res = await fetch(url, {signal: AbortSignal.timeout(5000)});
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (request === healthRequest) renderHealth(data);
  } catch {
    if (request !== healthRequest) return;
    show("healthCounts", "Журнал временно недоступен");
    $("healthRows").replaceChildren();
    $("healthPages").hidden = true;
  } finally {
    if (request === healthRequest) healthTimer = setTimeout(loadHealth, document.hidden ? 60000 : 10000);
  }
}
function healthNavigate(page) {
  healthPage = page;
  $("health").querySelector(".scroll").scrollTop = 0;
  loadHealth();
}
$("healthHours").onchange = $("healthKind").onchange = () => healthNavigate(0);
$("healthPrev").onclick = () => healthNavigate(healthPage-1);
$("healthNext").onclick = () => healthNavigate(healthPage+1);
loadHealth();

async function refresh() {
  clearTimeout(pending);
  const request = ++refresh.id;
  try {
    const res = await fetch("/api?" + (hour ? "hour" : "") + "&" + (pps ? "pps" : ""),
      {signal: AbortSignal.timeout(5000)});
    if (!res.ok) throw Error(res.status);
    const data = await res.json();
    if (request === refresh.id) render(data);
  } catch {
    if (request !== refresh.id) return;
    show("status", "Связь потеряна · " + (latest ? clock(latest.time) : "нет данных"));
    $("status").className = "warn";
  } finally {
    if (request === refresh.id) pending = setTimeout(refresh, document.hidden ? 15000 : 2000);
  }
}
refresh.id = 0;
for (const id of ["units", "period"]) {
  const buttons = Array.from($(id).children);
  buttons.forEach((button, i) => button.onclick = () => {
    buttons.forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    if (id === "units") pps = i === 1;
    else hour = i === 1;
    refresh();
  });
}
$("server").onchange = () => latest && players(latest);
window.onresize = () => latest && draw(latest);
document.onvisibilitychange = refresh;
refresh();
