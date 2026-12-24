"use strict";
// Stacked areas (or plain lines from zero) over time with a crosshair. Draws on a canvas inside .plot and
// shows exact values in the .tip element next to it.
function timeChart(canvas) {
  const ctx = canvas.getContext("2d");
  const tip = canvas.parentElement.querySelector(".tip");
  const css = key => getComputedStyle(document.documentElement).getPropertyValue(key).trim();
  const ink = css("--muted"), grid = css("--line"), warn = css("--warn"), text = css("--text");
  let view, hover = null, scale;

  function label(t, exact) {
    const date = new Date(t * 1000);
    const span = view.to - view.from;
    const time = date.toLocaleTimeString("ru-RU", span > 3600 || (!exact && span > 300) ?
      {hour:"2-digit", minute:"2-digit"} : {});
    return span > 86400 || (exact && span > 3600) ?
      date.toLocaleDateString("ru-RU", {day:"2-digit", month:"2-digit"}) + " " + time : time;
  }

  // view: points [[t, value, ...]], series [{name, color}] from the bottom up,
  // from, to, gap (longest distance between connected points), title, format,
  // floor (smallest top of the axis), lines (do not stack the series), limit, attacks, lost, notes(point).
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
    let peak = Math.max(view.floor, ...points.flatMap(p => series.map((_, i) => sum(p, i + 1))));
    // Show the alert threshold once traffic comes close to it.
    if (view.limit && peak > view.limit / 2) peak = Math.max(peak, view.limit);
    const unit = 10 ** Math.floor(Math.log10(peak / 5));
    const top = 5 * Math.ceil(peak / (5 * unit) - 1e-9) * unit;
    const left = Math.max(46, ctx.measureText(fmt(top, 2)).width + 20);
    const width = w - left - 36, base = h - 26, height = base - 28;
    const x = t => left + (t - from) * width / (to - from);
    const y = n => base - n * height / top;
    scale = {x, left, width};

    ctx.fillStyle = ink;
    ctx.fillText(view.title, 16, 13);
    ctx.strokeStyle = grid;
    ctx.beginPath();
    ctx.textAlign = "right";
    for (let i = 0; i <= 5; i += height > 100 ? 1 : 5) {
      ctx.fillText(fmt(i * top / 5, 2), left - 8, y(i * top / 5) + 4);
      ctx.moveTo(left, y(i * top / 5));
      ctx.lineTo(left + width, y(i * top / 5));
    }
    ctx.textAlign = "center";
    const count = Math.max(2, Math.min(10, Math.floor(width / 95)));
    for (let i = 0; i <= count; i++) {
      const t = from + (to - from) * i / count;
      ctx.fillText(label(t), x(t), h - 5);
      ctx.moveTo(x(t), 28);
      ctx.lineTo(x(t), base);
    }
    ctx.stroke();

    for (const [start, end] of view.attacks || []) {
      const a = Math.max(left, x(start)), b = Math.min(left + width, x(end));
      ctx.fillStyle = warn + "2e";
      ctx.fillRect(a, 28, Math.max(3, b - a), height);
    }
    if (!points.length) {
      ctx.fillStyle = ink;
      ctx.fillText(view.empty, left + width / 2, 28 + height / 2);
    }

    const runs = [];
    for (const p of points) {
      const run = runs.at(-1);
      if (run && p[0] - run.at(-1)[0] <= view.gap) run.push(p);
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

    ctx.fillStyle = warn;
    for (const [t] of view.lost || []) {
      const a = x(Math.min(to, Math.max(from, t)));
      ctx.beginPath();
      ctx.moveTo(a - 5, 19);
      ctx.lineTo(a + 5, 19);
      ctx.lineTo(a, 27);
      ctx.fill();
    }
    if (view.limit && view.limit <= top) {
      ctx.strokeStyle = warn;
      ctx.lineWidth = 1;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(left, y(view.limit));
      ctx.lineTo(left + width, y(view.limit));
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.textAlign = "left";
      ctx.fillText("порог", left + 6, y(view.limit) - 5);
    }
    inspect();
  }

  const nearest = t => view.points.reduce((best, p) =>
    !best || Math.abs(p[0] - t) < Math.abs(best[0] - t) ? p : best, null);

  function inspect() {
    const point = hover == null ? null : nearest(hover);
    tip.hidden = !point;
    if (!point) return;
    const a = scale.x(point[0]);
    ctx.strokeStyle = text;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(a, 28);
    ctx.lineTo(a, canvas.clientHeight - 26);
    ctx.stroke();
    const head = document.createElement("small");
    head.textContent = label(point[0], true);
    tip.replaceChildren(head);
    view.series.forEach((s, i) => {
      const line = document.createElement("div"), value = document.createElement("b");
      const key = document.createElement("i");
      key.style.background = s.color;
      value.textContent = view.format(point[i+1]);
      line.append(key, value, " " + s.name);
      tip.append(line);
    });
    for (const note of view.notes?.(point) || []) {
      const line = document.createElement("div");
      line.textContent = note;
      tip.append(line);
    }
    const right = a > scale.left + scale.width / 2;
    tip.style.left = right ? "auto" : a + 12 + "px";
    tip.style.right = right ? canvas.clientWidth - a + 12 + "px" : "auto";
  }

  function point(t) {
    hover = t;
    draw();
  }
  canvas.onpointermove = canvas.onpointerdown = ev => {
    if (!scale) return;
    point(view.from + (ev.offsetX - scale.left) * (view.to - view.from) / scale.width);
  };
  canvas.onpointerleave = canvas.onblur = () => point(null);
  canvas.tabIndex = 0;
  canvas.onkeydown = ev => {
    if (!view?.points.length || !["ArrowLeft", "ArrowRight"].includes(ev.key)) return;
    ev.preventDefault();
    const last = view.points.length - 1;
    const i = hover == null ? last + 1 : view.points.indexOf(nearest(hover));
    point(view.points[Math.min(last, Math.max(0, i + (ev.key === "ArrowLeft" ? -1 : 1)))][0]);
  };
  window.addEventListener("resize", () => draw());
  return draw;
}
