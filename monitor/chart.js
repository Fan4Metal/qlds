"use strict";
// Stacked areas (or plain lines from zero) over time with a crosshair. Draws on a canvas inside .plot and
// shows exact values in the .tip element next to it. Dragging, the wheel, a pinch
// and the keyboard ask for another time window with move(from, to), move() resets it.
// Dragging the axis on the left or the wheel over it changes the height of the scale, and so
// does draw.stretch(factor, top). Without a factor it fits the data again. stretched() is told.
const TICKS = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200,
  86400, 172800, 432000, 864000, 1296000];
// One press of a key, for the time, the height and the map alike.
const ZOOM_STEP = 1.1;
/* A slider for a scale. Each step changes it by the same share, so it is as fine at one end
   as at the other. ends() gives {left, right, now}, the scale at both ends and now, or null.
   act(scale, ends) sets another one. Returns a function that brings the slider up to date. */
function scaleSlider(input, ends, act) {
  const steps = +input.max;
  // As it was taken: new data must not move anything under the hand.
  let held = null;
  const release = () => { held = null; };
  input.onpointerdown = () => { held = ends(); };
  input.onblur = release;
  for (const type of ["pointerup", "pointercancel"]) window.addEventListener(type, release);
  input.oninput = () => {
    const at = held || ends();
    if (at) act(at.left * (at.right / at.left) ** (input.value / steps), at);
  };
  return text => {
    const at = ends();
    input.disabled = !at;
    if (at && !held) input.value = steps * Math.log(at.now / at.left) / Math.log(at.right / at.left);
    input.setAttribute("aria-valuetext", at ? text(at.now) : "");
  };
}
// All charts of the page: the cursor of one shows the same moment on the others.
const timeCharts = [];
// The top of an axis with five round steps.
function roundTop(peak) {
  const unit = 10 ** Math.floor(Math.log10(peak / 5));
  return 5 * Math.ceil(peak / (5 * unit) - 1e-9) * unit;
}
// The round step of the lines on an axis with any top, three to six of them.
function roundStep(top) {
  const unit = 10 ** Math.floor(Math.log10(top / 5));
  return unit * [1, 2, 5, 10].find(n => top / (n * unit) < 6);
}
function timeChart(canvas, move, stretched = () => {}) {
  const ctx = canvas.getContext("2d");
  const tip = canvas.parentElement.querySelector(".tip");
  const css = key => getComputedStyle(document.documentElement).getPropertyValue(key).trim();
  const ink = css("--muted"), grid = css("--line"), warn = css("--warn"), text = css("--text");
  let view, hover = null, guide = null, scale, seen = [];
  // The top of the scale chosen by hand, null while it fits the data.
  let height = null;
  // Yellow marks: events closer than their width share one. A click pins its list.
  let marks = [], pinned = null, listed = "";

  const day = date => date.toLocaleDateString(LOCALE, {day:"2-digit", month:"2-digit"});
  function label(t) {
    const date = new Date(t * 1000), long = view.to - view.from > 3600;
    const time = date.toLocaleTimeString(LOCALE, long ? {hour:"2-digit", minute:"2-digit"} : {});
    return long ? day(date) + " " + time : time;
  }
  // Midnight shows the day that begins.
  function tick(t, step) {
    const date = new Date(t * 1000);
    if (step >= 86400 || (step >= 60 && !date.getHours() && !date.getMinutes())) return day(date);
    return date.toLocaleTimeString(LOCALE, step < 60 ? {} : {hour:"2-digit", minute:"2-digit"});
  }

  // view: points [[t, value, ...]], series [{name, color}] from the bottom up,
  // from, to, gap (longest distance between connected points), title, format,
  // early [time, gap] (points before that time are further apart),
  // floor (smallest top of the axis), lines (do not stack the series), limit, notes(point),
  // attacks [[start, end, ...]], calm (fit the axis to the time outside them, give or take reach,
  // and to the traffic below limit: the record of an attack may be incomplete),
  // lost [{start, ...}] in the order of time and event(item) that describes one of them.
  const gapAt = p => view.early && p[0] < view.early[0] ? view.early[1] : view.gap;
  function draw(next) {
    if (next) view = next;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!view || !w) return;
    canvas.width = w * devicePixelRatio;
    canvas.height = h * devicePixelRatio;
    ctx.scale(devicePixelRatio, devicePixelRatio);
    ctx.font = "12px Segoe UI, sans-serif";
    const {points, series, from, to} = view;
    const sum = (p, n) => view.lines ? n && (p[n] ?? 0) : p.slice(1, n + 1).reduce((a, b) => a + (b ?? 0), 0);
    // Points outside the window only lead the line to its edges.
    seen = points.filter(p => p[0] >= from && p[0] <= to);
    const level = p => Math.max(...series.map((_, i) => sum(p, i + 1)));
    const hit = p => view.attacks?.some(([a, b]) => a - view.reach <= p[0] && p[0] <= b + view.reach);
    const calm = p => !hit(p) && !(view.limit && level(p) > view.limit);
    const quiet = view.calm ? seen.filter(calm) : [];
    let peak = (quiet.length ? quiet : seen).reduce((n, p) => Math.max(n, level(p)), view.floor);
    // Show the alert threshold once traffic comes close to it.
    if (view.limit && peak > view.limit / 2) peak = Math.max(peak, view.limit);
    // A height chosen by hand is kept as it is: rounded, it would move in leaps.
    const top = height ?? roundTop(peak), step = height == null ? top / 5 : roundStep(top);
    const lines = Math.floor(top / step + 1e-9);
    const left = Math.max(46, ctx.measureText(fmt(lines * step, 2)).width + 20);
    const width = w - left - 36, base = h - 26, tall = base - 28;
    const x = t => left + (t - from) * width / (to - from);
    const y = n => base - n * tall / top;
    const highest = seen.reduce((best, p) => !best || level(p) > level(best) ? p : best, null);
    // By hand the top goes well above the data and the alert threshold, even on a quiet day.
    scale = {x, left, width, top, least:view.floor / 5, loud:seen.some(p => !calm(p)),
      most:4 * Math.max(peak, highest ? level(highest) : 0, view.limit || 0)};

    ctx.fillStyle = ink;
    const title = view.title + (!highest || level(highest) <= top ? "" :
      height != null ? tr(" · пики выше шкалы") : tr(" · пики атак выше шкалы"));
    ctx.fillText(title, 16, 13);
    caption(highest && level(highest), highest, left + width, left + width - 32 - ctx.measureText(title).width);
    ctx.strokeStyle = grid;
    ctx.beginPath();
    ctx.textAlign = "right";
    for (let i = 0; i <= lines; i += tall > 100 ? 1 : lines) {
      ctx.fillText(fmt(i * step, 2), left - 8, y(i * step) + 4);
      ctx.moveTo(left, y(i * step));
      ctx.lineTo(left + width, y(i * step));
    }
    ctx.textAlign = "center";
    const count = Math.max(2, Math.min(10, Math.floor(width / 70)));
    const every = TICKS.find(n => to - from <= n * count) || TICKS.at(-1);
    const zone = new Date(to * 1000).getTimezoneOffset() * 60;
    for (let t = Math.ceil((from - zone) / every) * every + zone; t <= to; t += every) {
      ctx.fillText(tick(t, every), x(t), h - 5);
      ctx.moveTo(x(t), 28);
      ctx.lineTo(x(t), base);
    }
    ctx.stroke();

    if (!seen.length) {
      ctx.fillStyle = ink;
      ctx.fillText(view.empty, left + width / 2, 28 + tall / 2);
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(left, 26, width, tall + 4);
    ctx.clip();
    ctx.fillStyle = warn + "2e";
    for (const [start, end] of view.attacks || [])
      ctx.fillRect(x(start), 28, Math.max(3, x(end) - x(start)), tall);
    const runs = [];
    for (const p of points) {
      const run = runs.at(-1);
      if (run && p[0] - run.at(-1)[0] <= gapAt(run.at(-1))) run.push(p);
      else runs.push([p]);
    }
    // Upper layers first: an empty one stays hidden behind the layer below.
    for (let n = series.length; n > 0; n--) {
      ctx.strokeStyle = series[n-1].color;
      ctx.fillStyle = series[n-1].color + "40";
      ctx.lineWidth = 2;
      for (const run of runs) {
        const edge = run.map(p => [x(p[0]), y(sum(p, n))]);
        if (edge.length === 1) edge.unshift([edge[0][0] - 2, edge[0][1]]);
        ctx.beginPath();
        edge.forEach(([a, b]) => ctx.lineTo(a, b));
        ctx.stroke();
        const below = run.map(p => [x(p[0]), y(sum(p, n - 1))]).reverse();
        if (below.length === 1) below.push([edge[0][0], below[0][1]]);
        below.forEach(([a, b]) => ctx.lineTo(a, b));
        ctx.fill();
      }
    }
    ctx.restore();

    marks = [];
    for (const item of view.lost || []) {
      if (item.start < from || item.start > to) continue;
      const last = marks.at(-1), a = x(item.start);
      if (last && a - last.first <= 10) last.items.push(item);
      else marks.push({first:a, items:[item]});
    }
    ctx.fillStyle = warn;
    for (const mark of marks) {
      const a = mark.x = (mark.first + x(mark.items.at(-1).start)) / 2;
      ctx.beginPath();
      ctx.moveTo(a - 5, 19);
      ctx.lineTo(a + 5, 19);
      ctx.lineTo(a, 27);
      ctx.fill();
    }
    // On a high scale it would merge with the bottom.
    if (view.limit && view.limit <= top && base - y(view.limit) >= 10) {
      ctx.strokeStyle = warn;
      ctx.lineWidth = 1;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(left, y(view.limit));
      ctx.lineTo(left + width, y(view.limit));
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.textAlign = "left";
      ctx.fillText(tr("порог тревоги"), left + 6, y(view.limit) - 5);
    }
    inspect();
  }

  // On the right of the title: the values under the cursor of another chart or the peak.
  function caption(peak, highest, right, room) {
    const at = hover == null && guide != null ? nearest(guide) : null;
    let texts;
    if (at && Math.abs(at[0] - guide) <= 2 * gapAt(at)) {
      const values = view.series.map((s, i) => [view.format(at[i+1]), s.name]);
      texts = [label(at[0]) + " · " + values.map(([n, name]) => n + " " + name).join(" · "),
        values.map(([n]) => n).join(" · ")];
    } else if (peak && hover == null) {
      texts = [tr("макс. ") + view.format(peak) + " · " + label(highest[0]), tr("макс. ") + view.format(peak)];
    }
    const value = texts?.find(s => ctx.measureText(s).width <= room);
    if (!value) return;
    ctx.textAlign = "right";
    ctx.fillText(value, right, 13);
    ctx.textAlign = "left";
  }

  const nearest = t => seen.reduce((best, p) =>
    !best || Math.abs(p[0] - t) < Math.abs(best[0] - t) ? p : best, null);

  const markAt = (a, reach) => marks.filter(m => Math.abs(m.x - a) <= reach)
    .sort((m, n) => Math.abs(m.x - a) - Math.abs(n.x - a))[0];
  const small = value => {
    const el = document.createElement("small");
    el.textContent = value;
    return el;
  };

  function inspect() {
    const held = pinned && marks.find(m => m.items.some(i => i.start === pinned.start && i.name === pinned.name));
    if (!held) pinned = null;
    tip.classList.toggle("pinned", !!held);
    const near = held || (hover == null ? null : markAt(scale.x(hover), 8));
    const point = held || hover == null ? null : nearest(hover);
    tip.hidden = !point && !near;
    if (tip.hidden) {
      if (guide != null && guide >= view.from && guide <= view.to) cursor(scale.x(guide), ink);
      return;
    }
    const a = near ? near.x : scale.x(point[0]);
    cursor(a, text);
    const right = a > scale.left + scale.width / 2;
    tip.style.left = right ? "auto" : a + 12 + "px";
    tip.style.right = right ? canvas.clientWidth - a + 12 + "px" : "auto";
    if (held) {
      // The list has buttons: leave it alone until its events change.
      const key = held.items.map(i => i.start + " " + i.name).join();
      if (key === listed) return;
      listed = key;
      const close = document.createElement("button");
      close.textContent = "✕";
      close.title = tr("Закрыть");
      close.className = "close";
      close.onclick = () => pin(null);
      const days = [...new Set([held.items[0], held.items.at(-1)].map(i => day(new Date(i.start * 1000))))];
      tip.replaceChildren(close, small(days.join(" – ") + tr(" · событий ") + held.items.length), ...held.items.map(view.event));
      return;
    }
    listed = "";
    tip.replaceChildren(small(label(point ? point[0] : near.items[0].start)));
    if (point) view.series.forEach((s, i) => {
      const line = document.createElement("div"), value = document.createElement("b");
      const key = document.createElement("i");
      key.style.background = s.color;
      value.textContent = view.format(point[i+1]);
      line.append(key, value, " " + s.name);
      tip.append(line);
    });
    for (const note of point && view.notes?.(point) || []) {
      const line = document.createElement("div");
      line.textContent = note;
      tip.append(line);
    }
    if (near) {
      tip.append(...near.items.slice(0, 5).map(view.event));
      if (near.items.length > 5) tip.append(small(tr("и ещё ") + (near.items.length - 5) + tr(", щёлкните метку")));
    }
  }

  function cursor(a, color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(a, 28);
    ctx.lineTo(a, canvas.clientHeight - 26);
    ctx.stroke();
  }

  function pin(mark) {
    pinned = mark?.items[0] || null;
    listed = "";
    draw();
  }

  function follow(t) {
    if (guide === t && hover == null) return;
    guide = t;
    hover = null;
    draw();
  }
  function point(t) {
    hover = t;
    guide = null;
    draw();
    const moment = t == null || !seen.length ? t : nearest(t)[0];
    for (const other of timeCharts) if (other !== follow) other(moment);
  }
  const time = a => view.from + (a - scale.left) * (view.to - view.from) / scale.width;
  const zoom = (factor, t) => move(t - (t - view.from) * factor, t + (view.to - t) * factor);
  function pan(share) {
    const shift = (view.to - view.from) * share;
    move(view.from + shift, view.to + shift);
  }

  function stretch(factor, from = scale?.top) {
    if (factor == null) height = null;
    else if (from) height = Math.min(scale.most, Math.max(scale.least, from * factor));
    draw();
    stretched();
  }
  draw.stretch = stretch;
  draw.stretched = () => height != null;
  // The top now, the tops worth choosing and whether there is an attack to leave out.
  draw.heights = () => scale && {top:scale.top, least:scale.least, most:scale.most, loud:scale.loud};
  const onAxis = ev => ev.offsetX < scale.left && ev.offsetY > 20;

  // One pointer drags the window, two of them stretch it. The mouse also drags the axis.
  const pointers = new Map();
  let dragged = false, axis = null;
  canvas.onpointerdown = ev => {
    if (!scale || ev.button !== 0 || pointers.size >= 2 || axis) return;
    if (ev.pointerType !== "touch" && !pointers.size && onAxis(ev)) {
      axis = {y:ev.offsetY, top:scale.top};
      canvas.setPointerCapture(ev.pointerId);
      return;
    }
    if (!pointers.size) dragged = false;
    pointers.set(ev.pointerId, ev.offsetX);
    canvas.setPointerCapture(ev.pointerId);
    point(time(ev.offsetX));
  };
  canvas.onpointermove = ev => {
    if (!scale) return;
    if (axis) {
      if (Math.abs(ev.offsetY - axis.y) >= 3 || height != null) stretch(Math.exp((ev.offsetY - axis.y) / 100), axis.top);
      return;
    }
    if (!pointers.has(ev.pointerId)) {
      const grip = onAxis(ev);
      canvas.style.cursor = grip ? "ns-resize" : ev.offsetY < 34 && markAt(ev.offsetX, 8) ? "pointer" : "";
      if (!pointers.size && (!grip || hover != null)) point(grip ? null : time(ev.offsetX));
      return;
    }
    // A click may tremble.
    if (!dragged && Math.abs(ev.offsetX - pointers.get(ev.pointerId)) < 5) return;
    dragged = true;
    if (hover != null) point(null);
    const [a, b] = pointers.values();
    pointers.set(ev.pointerId, ev.offsetX);
    const [c, d] = pointers.values();
    // Fingers that meet or cross would turn the window inside out.
    if (b != null && (a - b) * (c - d) < 400) return;
    const span = (view.to - view.from) * (b == null ? 1 : (a - b) / (c - d));
    const from = time(a) - (c - scale.left) * span / scale.width;
    move(from, from + span);
  };
  canvas.onpointerup = ev => {
    // A finger needs more room than a mouse.
    const wide = ev.pointerType === "mouse" ? 0 : 8;
    axis = null;
    if (pointers.delete(ev.pointerId) && !dragged && !pointers.size)
      pin(ev.offsetY < 34 + wide ? markAt(ev.offsetX, 8 + wide) : null);
  };
  canvas.onpointercancel = canvas.onlostpointercapture = ev => {
    pointers.delete(ev.pointerId);
    axis = null;
  };
  canvas.onpointerleave = canvas.onblur = () => { if (!pointers.size) point(null); };
  // The page keeps scrolling over a chart until it is clicked.
  canvas.addEventListener("wheel", ev => {
    if (!scale || !(ev.ctrlKey || document.activeElement === canvas)) return;
    ev.preventDefault();
    const sideways = Math.abs(ev.deltaX) > Math.abs(ev.deltaY);
    const delta = Math.max(-100, Math.min(100, (sideways ? ev.deltaX : ev.deltaY) * (ev.deltaMode ? 33 : 1)));
    if (sideways) pan(delta / 1000);
    else if (onAxis(ev)) stretch(Math.exp(delta / 1600));
    else zoom(Math.exp(delta / 1600), Math.min(view.to, Math.max(view.from, time(ev.offsetX))));
  }, {passive: false});
  canvas.ondblclick = ev => scale && onAxis(ev) ? stretch() : move();
  canvas.tabIndex = 0;
  canvas.onkeydown = ev => {
    if (!scale || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    const side = {ArrowLeft:-1, ArrowRight:1}[ev.key];
    if (side && ev.shiftKey) pan(side / 4);
    else if (side && seen.length) {
      const last = seen.length - 1;
      const i = hover == null ? last + 1 : seen.indexOf(nearest(hover));
      point(seen[Math.min(last, Math.max(0, i + side))][0]);
    } else if (ev.key === "ArrowUp") stretch(1 / ZOOM_STEP);
    else if (ev.key === "ArrowDown") stretch(ZOOM_STEP);
    else if ("+=".includes(ev.key)) zoom(1 / ZOOM_STEP, hover ?? view.to);
    else if (ev.key === "-") zoom(ZOOM_STEP, hover ?? view.to);
    else if (ev.key === "Home") move();
    else if (ev.key === "Enter" && hover != null) pin(markAt(scale.x(hover), 8));
    else if (ev.key === "Escape" && pinned) pin(null);
    else return;
    ev.preventDefault();
  };
  window.addEventListener("resize", () => draw());
  timeCharts.push(follow);
  return draw;
}
