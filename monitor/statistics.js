"use strict";
/* Charts about all players of a period. geography.js loads the report for every tab
   and passes it here with the "report" event, null when there is none. */
(() => {
  const DAY = {day:"numeric", month:"short"};
  const date = day => utcDay(day, new Date(day * 86400000).getUTCFullYear() === new Date().getUTCFullYear() ?
    DAY : {...DAY, year:"numeric"});
  const hours = seconds => seconds < 360000 ? duration(seconds) : fmt(seconds / 3600, 0, tr(" ч"));
  let report = null;

  /* Something with a chosen item: the pointer picks one, arrows move by the given steps.
     The choice survives an update of the data. */
  function picker(box, keys, choose) {
    let index = null, items = [];
    function pick(next) {
      index = next != null && items[next] ? next : null;
      items.forEach((el, i) => el.classList.toggle("chosen", i === index));
      choose(index, items[index]);
    }
    box.onpointermove = box.onpointerdown = ev => {
      const item = ev.target.closest("[data-item]");
      if (item) pick(+item.dataset.item);
    };
    box.onpointerleave = ev => { if (ev.pointerType === "mouse") pick(null); };
    box.onblur = () => pick(null);
    box.onkeydown = ev => {
      if (!Object.hasOwn(keys, ev.key) || !items.length) return;
      ev.preventDefault();
      if (index == null) pick(items.length - 1);
      else if (items[index + keys[ev.key]]) pick(index + keys[ev.key]);
    };
    return list => {
      items = list;
      items.forEach((el, i) => { el.dataset.item = i; });
      pick(index);
    };
  }

  // The nearest round top of an axis with up to five steps.
  function scale(max, whole) {
    let unit = 10 ** Math.floor(Math.log10(max / 5));
    unit *= [1, 2, 5, 10].find(n => n * unit * 5 >= max * (1 - 1e-9));
    if (whole) unit = Math.max(1, unit);
    return {unit, top:unit * Math.max(1, Math.ceil(max / unit - 1e-9))};
  }

  /* Columns in the box `id`. An item: {parts:[numbers from the top down], tick (text of
     the axis), title, facts:[[value, name, class of the key]]}. With `caps` a number
     stands on every column instead of an axis, for a chart of a few columns. */
  function columns(id) {
    const box = $(id), tip = node("div", "", "tip"), plot = node("div", "", "plane");
    const axis = node("div", "", "ticks");
    let items = [];
    box.tabIndex = 0;
    box.setAttribute("role", "img");
    box.replaceChildren(plot, axis, tip);
    tip.setAttribute("role", "status");
    tip.hidden = true;
    const update = picker(box, {ArrowLeft:-1, ArrowRight:1}, (index, bar) => {
      tip.hidden = !bar;
      if (!bar) return;
      const {title, facts} = items[index];
      tip.replaceChildren(node("div", title), ...facts.map(([value, name, key]) => {
        const line = node("div", "");
        if (key) line.append(node("i", "", key));
        line.append(name + " ", node("b", value));
        return line;
      }));
      // Beside the column, on the side with more space.
      const x = bar.offsetLeft + bar.offsetWidth / 2, right = x > box.clientWidth / 2;
      tip.style.left = right ? "auto" : x + 16 + "px";
      tip.style.right = right ? box.clientWidth - x + 16 + "px" : "auto";
    });
    return (list, {name, whole = true, caps = false, unit = ""}) => {
      items = list;
      const sum = item => item.parts.reduce((a, b) => a + b, 0);
      const max = Math.max(...list.map(sum)), {unit:step, top} = scale(max || 1, whole);
      box.classList.toggle("caps", caps);
      box.classList.toggle("dense", list.length > 20);
      box.setAttribute("aria-label", name + tr(". Стрелки влево и вправо показывают значения."));
      const lines = [];
      for (let i = 0; !caps && i * step <= top * 1.001; i++) {
        const line = node("div", "", "level");
        line.append(node("span", fmt(i * step, 2) + (i ? unit : "")));
        line.style.bottom = 100 * i * step / top + "%";
        lines.push(line);
      }
      const bars = list.map(item => {
        const bar = node("div", "", "bar"), total = sum(item);
        if (caps && total) bar.append(node("b", fmt(total)));
        item.parts.forEach((value, i) => {
          if (!value) return;
          const part = node("i", "", "part" + i);
          part.style.height = 100 * value / (caps ? max : top) + "%";
          bar.append(part);
        });
        return bar;
      });
      plot.replaceChildren(...lines, ...bars);
      axis.replaceChildren(...list.map(item => {
        const place = node("div", "");
        if (item.tick) place.append(node("span", item.tick));
        return place;
      }));
      update(bars);
    };
  }
  const drawPlayers = columns("statPlayers"), drawHours = columns("statHours");
  const drawPing = columns("statPing"), drawTime = columns("statTime");

  function tile(id, value, note = "") {
    show(id, value);
    show(id + "Note", note);
  }
  function tiles() {
    const {players, trends, activity} = report;
    const pings = players.map(p => p[4]).filter(p => p != null).sort((a, b) => a - b), half = pings.length >> 1;
    const seconds = players.reduce((n, p) => n + p[3], 0), several = trends.today > trends.start;
    tile("statCount", fmt(players.length), tr("впервые ") + fmt(trends.daily.reduce((n, d) => n + d[2], 0)));
    tile("statDaily", fmt(trends.average, trends.average < 10 ? 1 : 0),
      several && trends.busiest ? tr("максимум ") + fmt(trends.busiest[0]) + ", " + date(trends.busiest[1]) : "");
    tile("statSeconds", hours(seconds), players.length ? tr("на игрока ") + duration(seconds / players.length) : "");
    const peak = activity?.peak, short = activity && trends.today - trends.start >= activity.days;
    tile("statPeak", peak ? fmt(peak[0]) : "—", (short ? tr("за ") + activity.days + tr(" дней, ") : "") + (peak ? brief(peak[1]) : ""));
    tile("statMedian", pings.length ? fmt((pings[half] + pings[pings.length - 1 - half]) / 2, 0, tr(" мс")) : "—",
      pings.length ? tr("у игроков от ") + fmt(pings[0]) + tr(" до ") + fmt(pings.at(-1), 0, tr(" мс")) : "");
    // The report has up to a thousand cities.
    const {length} = report.cities;
    tile("statCities", fmt(length) + (length < 1000 ? "" : "+"),
      tr("стран ") + Object.entries(report.countries).filter(([cc, c]) => cc !== "??" && c[0]).length);
  }

  function trends() {
    const {first, start, today, step, daily} = report.trends, weeks = step === 7;
    $("statTrends").hidden = report.days === 1;
    // Two weeks at least, or a few first days would look like a whole period.
    let from = Math.max(today - report.days + 1, Math.min(start, today - 13));
    if (weeks) from -= (from + 3) % 7;
    const known = new Map(daily.map(d => [d[0], d])), days = [];
    for (let day = from; day <= today; day += step) days.push(day);
    const every = Math.ceil(days.length / 4.5);
    const label = day => (weeks ? tr("Неделя с ") : "") + date(day) + (day + step > today ? tr(", ещё идёт") : "");
    const none = day => [["", first == null || day + step <= first ? tr("Записей ещё не было") : tr("Никто не играл")]];
    // The last day has a label, the others are counted from it.
    const tick = (day, i) => (days.length - 1 - i) % every ? "" : utcDay(day, DAY);
    show("statPlayersTitle", weeks ? tr("Игроки по неделям") : tr("Игроки по дням"));
    show("statHoursTitle", weeks ? tr("Время в игре по неделям") : tr("Время в игре по дням"));
    drawPlayers(days.map((day, i) => {
      const [, count = 0, fresh = 0] = known.get(day) || [];
      return {parts:[fresh, count - fresh], tick:tick(day, i), title:label(day), facts:count ?
        [[fmt(count), tr("Всего")], [fmt(fresh), tr("Впервые"), "part0"], [fmt(count - fresh), tr("Остальные"), "part1"]] : none(day)};
    }), {name:$("statPlayersTitle").textContent});
    drawHours(days.map((day, i) => {
      const [, count, , seconds = 0] = known.get(day) || [];
      return {parts:[seconds / 3600], tick:tick(day, i), title:label(day), facts:count ?
        [[hours(seconds), tr("Всего")], [duration(seconds / count), tr("На игрока")]] : none(day)};
    }), {name:$("statHoursTitle").textContent, whole:false, unit:tr(" ч")});
    $("statRows").replaceChildren();
    for (const [day, count, fresh, seconds, ping] of [...daily].reverse())
      row("statRows", [label(day), fmt(count), fmt(fresh), hours(seconds), fmt(ping, 0, tr(" мс"))]);
    if (!daily.length) row("statRows", [tr("За период нет игр")], true);
  }

  // Players in every band, the last one has no upper limit.
  const TIMES = [[600, tr("до 10 мин")], [1800, tr("10–30 мин")], [3600, tr("30–60 мин")], [7200, tr("1–2 ч")], [18000, tr("2–5 ч")],
    [72000, tr("5–20 ч")], [180000, tr("20–50 ч")], [Infinity, tr("от 50 ч")]];
  function bands() {
    const {players} = report, share = (n, total) => [[fmt(n), tr("Игроков")], [percent(ratio(n, total)), tr("Доля")]];
    const pings = players.map(p => p[4]).filter(p => p != null), counts = Array(11).fill(0);
    for (const ping of pings) counts[Math.min(10, Math.floor(ping / 20))]++;
    const used = Math.max(6, counts.findLastIndex(n => n) + 1);
    drawPing(counts.slice(0, used).map((n, i) => ({parts:[n], tick:i === 10 ? "200+" : `${i * 20}–${i * 20 + 19}`,
      title:i === 10 ? tr("Пинг от 200 мс") : tr`Пинг ${i * 20}–${i * 20 + 19} мс`, facts:share(n, pings.length)})),
      {name:tr("Игроки по среднему пингу"), caps:true});
    drawTime(TIMES.map(([end, name], i) => {
      const n = players.filter(p => p[3] < end && p[3] >= (TIMES[i - 1]?.[0] ?? 0)).length;
      return {parts:[n], tick:name, title:tr("В игре ") + name, facts:share(n, players.length)};
    }), {name:tr("Игроки по времени в игре"), caps:true});
  }

  /* The average number of players by the day of the week and the hour of this browser. */
  const WEEK = [tr("Пн"), tr("Вт"), tr("Ср"), tr("Чт"), tr("Пт"), tr("Сб"), tr("Вс")];
  const heat = $("statHeat"), clean = n => fmt(n, 1);
  let cells = [];
  const updateHeat = picker(heat, {ArrowLeft:-1, ArrowRight:1, ArrowUp:-24, ArrowDown:24}, (index, cell) => {
    show("statHeatNow", cell ? cell.ariaLabel : tr("Наведите на клетку, чтобы увидеть значение"));
  });
  function week() {
    const {activity} = report;
    $("statWeek").hidden = report.days === 1 || !activity?.hours.length;
    if ($("statWeek").hidden) return;
    const sums = Array.from({length:168}, () => [0, 0]);
    for (const [hour, online, minutes] of activity.hours) {
      const time = new Date(hour * 3600000), sum = sums[(time.getDay() + 6) % 7 * 24 + time.getHours()];
      sum[0] += online * minutes;
      sum[1] += minutes;
    }
    const means = sums.map(([online, minutes]) => minutes ? online / minutes : null), max = Math.max(...means);
    if (!cells.length) {
      const head = heat.createTHead().insertRow(), body = heat.createTBody();
      head.append(node("th", ""), ...Array.from({length:24}, (_, h) => node("th", h % 3 ? "" : String(h))));
      for (const name of WEEK) {
        const line = body.insertRow();
        line.append(node("th", name));
        for (let h = 0; h < 24; h++) line.insertCell();
      }
      cells = Array.from(body.querySelectorAll("td"));
    }
    cells.forEach((cell, i) => {
      const mean = means[i], h = i % 24;
      cell.className = mean == null ? "unknown" : "";
      // One hue from dark to light; an hour without players keeps the color of the table.
      cell.style.background = mean ? `color-mix(in oklab, var(--input) ${Math.round(100 * mean / max)}%, var(--heat))` : "";
      cell.ariaLabel = `${WEEK[i / 24 | 0]}, ${h}:00–${h + 1}:00: ` +
        (mean == null ? tr("нет записей") : tr("в среднем игроков ") + clean(mean));
    });
    show("statHeatMax", clean(max));
    updateHeat(cells);
  }

  // The largest groups by the number of players: [name, players, seconds].
  function ranking(id, list, empty) {
    const most = Math.max(...list.map(item => item[1]));
    $(id).replaceChildren();
    for (const [name, count, seconds] of list) {
      const line = row(id, ["", "", fmt(count), hours(seconds)]), bar = node("i", "");
      line.cells[0].append(name);
      bar.style.width = 100 * count / most + "%";
      line.cells[1].append(bar);
    }
    if (!list.length) row(id, [empty], true);
  }
  const top = list => list.sort((a, b) => b[1] - a[1] || b[2] - a[2]).slice(0, 8);
  function places() {
    const known = Object.entries(report.countries).filter(([, c]) => c[0]);
    ranking("statCountries", top(known.map(([cc, [count, seconds]]) =>
      [regionName(cc), count, seconds])), tr("За период нет игроков"));
    ranking("statTowns", top(report.cities.map(c => [c[1] + ", " + c[0], c[4], c[5]]))
      .map(([name, ...rest]) => [cityLink(name, ""), ...rest]), tr("За период нет городов"));
    servers();
  }
  function servers() {
    if (!report) return;
    const {sessions} = report.trends, count = sessions.reduce((n, s) => n + s[1], 0);
    ranking("statServers", top(sessions.map(([port, , players, seconds]) => [String(serverName(port)), players, seconds])),
      tr("Записи о сессиях ещё не накоплены"));
    show("statSessions", count ? tr("Сессий ") + fmt(count) + tr(", в среднем ") +
      duration(sessions.reduce((n, s) => n + s[3], 0) / count) : "");
    // The names of the servers come with the live state.
    if (!latest) setTimeout(servers, 1000);
  }

  document.addEventListener("report", ev => {
    report = ev.detail;
    $("statBody").classList.remove("loading");
    $("statBody").hidden = !report;
    if (!report) return show("statStatus", tr("Статистика временно недоступна"));
    const {first} = report.trends;
    show("statStatus", first == null ? tr("Записей ещё нет") : tr("Записи с ") + utcDay(first) + tr(", дни по UTC"));
    tiles();
    trends();
    bands();
    week();
    places();
  });
})();
