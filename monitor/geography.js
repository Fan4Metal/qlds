"use strict";
/* The map with its lists and the unique players: both come from /geography.
   statistics.js gets the same report. */
(() => {
  const map = $("map"), tip = $("mapTip");
  const ctx = map.getContext("2d");
  const presets = [
    [tr("Москва"),55.75,37.62], [tr("Санкт-Петербург"),59.94,30.31], [tr("Екатеринбург"),56.84,60.61],
    [tr("Новосибирск"),55.03,82.92], [tr("Варшава"),52.23,21.01], [tr("Франкфурт"),50.11,8.68],
    [tr("Хельсинки"),60.17,24.94], [tr("Амстердам"),52.37,4.90], [tr("Стамбул"),41.01,28.98],
    [tr("Алматы"),43.24,76.95]
  ];
  // A city is [country, name, lat, lon, players, seconds, ping].
  let world, report, dots = [], focus, timer, drawn;
  const rad = n => n * Math.PI / 180;
  function distance(lat, lon, a, b) {
    const h = Math.sin(rad(a-lat)/2)**2 +
      Math.cos(rad(lat))*Math.cos(rad(a))*Math.sin(rad(b-lon)/2)**2;
    return 12742 * Math.asin(Math.sqrt(Math.min(1,h)));
  }
  function rank() {
    const cities = report.cities;
    const weight = cities.reduce((sum,c) => sum+c[5],0);
    if (!weight) return show("distance", tr("Пока нет игрового времени с координатами."));
    // GeoIP often names a district or a suburb: the big city stands for them.
    const near = cities.slice(0,100).filter(c =>
      !presets.some(([,lat,lon]) => distance(lat,lon,c[2],c[3]) < 50));
    const [first, second, third] = [...presets, ...near.map(c => c.slice(1,4))].map(([name,lat,lon]) =>
      [name, cities.reduce((sum,c) => sum + c[5]*distance(lat,lon,c[2],c[3]),0) / weight]
    ).sort((a,b) => a[1]-b[1]).map(([name,km]) => [name, fmt(km,0,tr(" км"))]);
    show("distance", tr`Ближе всего к игрокам: ${first[0]}, в среднем ${first[1]}. ` +
      tr`Дальше: ${second.join(", ")}, и ${third.join(", ")}.`);
  }

  /* Mercator projection. The world is a unit square: u goes east from 180° W,
     v goes south from 78° N to 58° S. */
  const merc = lat => Math.log(Math.tan(Math.PI/4 + rad(Math.min(85, Math.max(-85, lat)))/2));
  const TOP = merc(78), SPAN = TOP - merc(-58), ASPECT = 2*Math.PI/SPAN;
  const project = (lat, lon) => [(lon+180)/360, (TOP-merc(lat))/SPAN];
  let zoom = 1, center = [.5,.5], preset = "players", frame;
  const clamp = (n, low, high) => Math.min(high, Math.max(low, n));
  // How much higher the canvas is than the world of the same width: a phone has a tall one.
  const tall = () => map.clientWidth ? map.clientHeight*ASPECT/map.clientWidth : 1;

  function view(z, [u, v], name = "") {
    zoom = clamp(z, 1, 32);
    const a = .5/zoom, b = Math.min(.5, tall()/zoom/2);
    center = [clamp(u, a, 1-a), clamp(v, b, 1-b)];
    preset = name;
    show("zoomReset", fmt(zoom, 1) + "×");
    $("zoomIn").disabled = zoom === 32;
    $("zoomOut").disabled = zoom === 1;
    for (const button of $("region").children) button.setAttribute("aria-pressed", String(button.value === preset));
    focus = null;
    if (!frame) frame = requestAnimationFrame(() => { frame = null; paint(); });
  }
  function fit(cities, name) {
    if (!cities.length) return view(1, [.5,.5], name);
    const [u, v] = [0,1].map(i => cities.map(c => project(c[2],c[3])[i]).sort((a,b) => a-b));
    const middle = side => (side[0]+side.at(-1))/2, size = side => side.at(-1)-side[0];
    view(Math.min(10, .82/size(u), .8*tall()/size(v)), [middle(u),middle(v)], name);
  }
  // Rare visits from the other end of the world would leave everybody else in one spot.
  function regulars() {
    const cities = report?.cities || [], total = cities.reduce((sum,c) => sum+c[5],0);
    let sum = 0;
    return cities.filter(c => {
      const needed = sum < total*.97;
      sum += c[5];
      return needed;
    });
  }
  function go(name) {
    if (name === "players") fit(regulars(), name);
    else if (name === "europe") view(360/84, project(53,28), name);
    else view(1, [.5,.5], name);
  }
  function transform(factor, from = [.5,.5], to = from) {
    const z = clamp(zoom*factor, 1, 32), high = tall();
    view(z, [center[0] + (from[0]-.5)/zoom - (to[0]-.5)/z,
      center[1] + ((from[1]-.5)/zoom - (to[1]-.5)/z)*high]);
  }

  /* The lists: countries, cities (of all countries or a chosen one), players of a city. */
  let list = "countries", country = "", selected = "";
  const cityKey = city => JSON.stringify(city.slice(0,4));
  const cityName = city => city[1] + ", " + city[0];
  const sortCountries = sorting("countrySort", lists), sortCities = sorting("citySort", lists);
  const sortRoster = sorting("rosterSort", lists);

  function link(text, action) {
    const button = node("button", text, "nick");
    button.onclick = action;
    return button;
  }
  function lists() {
    const index = report ? report.cities.findIndex(c => cityKey(c) === selected) : -1;
    const city = report?.cities[index];
    if (!city) selected = "";
    const level = !report ? "countries" : city ? "roster" : list;
    for (const button of $("placeList").children)
      button.setAttribute("aria-pressed", String((button.value === "countries") === (level === "countries")));
    $("countryPanel").hidden = level !== "countries";
    $("cityPanel").hidden = level !== "cities";
    $("rosterPanel").hidden = level !== "roster";
    show("placeTitle", city ? cityName(city) : level === "cities" && country ? regionName(country) : "");
    $("placeBack").hidden = !$("placeTitle").textContent;
    for (const id of ["countries", "cities", "cityRows"]) $(id).replaceChildren();
    if (!report) return row("countries", [tr("Статистика временно недоступна")], true);
    if (level === "roster") rosterList(index);
    else if (level === "cities") cityList();
    else countryList();
  }
  function rosterList(index) {
    const players = new Map(report.players.map(([id,name]) => [id,name]));
    for (const p of sortRoster(report.rosters[index].map(([id,days,seconds,ping]) =>
      ({id, name:players.get(id), days, seconds, ping})))) {
      const line = row("cityRows", ["", p.days, duration(p.seconds), fmt(p.ping,0,tr(" мс"))]), code = node("small", "");
      code.append(account(p.id));
      line.cells[0].append(nick(p.name, p.id), code);
    }
  }
  function cityList() {
    const rows = report.cities.filter(c => !country || c[0] === country)
      .map(c => ({city:c, name:c[1], cc:c[0], count:c[4], seconds:c[5], ping:c[6]}));
    for (const c of sortCities(rows)) {
      const line = row("cities", ["", c.cc, c.count, duration(c.seconds), fmt(c.ping,0,tr(" мс"))]);
      line.cells[0].append(link(c.name, () => openCity(c.city)));
    }
    if (!rows.length) row("cities", [tr("За период нет городов")], true);
  }
  function countryList() {
    const known = new Set(report.cities.map(c => c[0])), {allowed} = report;
    const rows = Object.entries(report.countries).map(([cc,[count,seconds,ping,denied]]) =>
      ({cc, name:regionName(cc), allowed:allowed && cc !== "??" ? (allowed.includes(cc) ? tr("Да") : tr("Нет")) : null,
        count:count || null, seconds:count ? seconds : null, ping, denied:denied || null}))
      .sort((a,b) => (b.seconds ?? -1)-(a.seconds ?? -1) || b.denied-a.denied);
    for (const c of sortCountries(rows)) {
      const line = row("countries", ["", c.allowed || "—", fmt(c.count), c.count ? duration(c.seconds) : "—",
        fmt(c.ping,0,tr(" мс")), fmt(c.denied)]);
      line.cells[0].append(known.has(c.cc) ? link(c.name, () => selectCountry(c.cc)) : c.name);
    }
    if (!rows.length) row("countries", [tr("За период нет данных")], true);
    $("countryTable").classList.toggle("no-allowed", !allowed);
    $("countryTable").classList.toggle("no-denied", rows.every(c => !c.denied));
  }

  function selectCity(city) {
    selected = cityKey(city);
    if (city[0] !== country) country = "";
    list = "cities";
    focus = null;
    lists();
    $("rosterPanel").scrollTop = 0;
    paint();
  }
  // From a player to their city. The chosen period may be too short to have it on the map.
  const longest = $("days").options[$("days").options.length-1].value;
  async function showCity(name, id) {
    if (cardView.open) cardView.close();
    location.hash = "geography";
    openTab();
    $("map").scrollIntoView({block:"nearest"});
    const find = () => {
      const same = (report?.cities || []).filter(c => cityName(c) === name);
      // Namesakes are told apart by the player.
      return same.find(c => report.rosters[report.cities.indexOf(c)].some(([player]) => player === id)) || same[0];
    };
    if (!find() && $("days").value !== longest) {
      $("days").value = longest;
      await load();
    }
    const city = find();
    if (city) openCity(city);
    else if (report) show("geoStatus", tr("Города ") + name + tr(" нет на карте."));
  }
  window.cityLink = (name, id) => {
    const button = link(name, () => showCity(name, id));
    button.title = tr("Показать на карте");
    return button;
  };

  function openCity(city) {
    view(Math.max(zoom, 6), project(city[2], city[3]));
    selectCity(city);
  }
  function selectCountry(cc) {
    [list, country, selected] = ["cities", cc, ""];
    fit(report.cities.filter(c => c[0] === cc), "");
    lists();
  }
  for (const button of $("placeList").children) button.onclick = () => {
    [list, country, selected] = [button.value, "", ""];
    lists();
    paint();
  };
  $("placeBack").onclick = () => {
    if (selected) selected = "";
    else country = "";
    lists();
    paint();
  };

  // Who is on the servers now, by city as the live list names it.
  function present() {
    const cities = new Map();
    for (const p of latest?.servers.filter(s => s.online).flatMap(s => s.players) || [])
      cities.set(p.location, [...cities.get(p.location) || [], p.name]);
    return cities;
  }

  function paint() {
    if (!world || !report || !map.clientWidth) return;
    const w = map.clientWidth, h = map.clientHeight;
    map.width = w * devicePixelRatio;
    map.height = h * devicePixelRatio;
    ctx.scale(devicePixelRatio,devicePixelRatio);
    const spot = ([u,v]) => [((u-center[0])*zoom+.5)*w, (v-center[1])*zoom*w/ASPECT + h/2];
    ctx.lineWidth = .65;
    ctx.strokeStyle = "#435361";
    ctx.fillStyle = "#21303e";
    for (const poly of world) {
      ctx.beginPath();
      for (const point of poly) ctx.lineTo(...spot(point));
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
    dots = [];
    ctx.lineWidth = 1;
    const here = present();
    for (const city of report.cities) {
      const [a, b] = spot(project(city[2],city[3]));
      if (a < 0 || a > w || b < 0 || b > h) continue;
      const r = 3 + 9*Math.sqrt(city[5]/Math.max(1,report.cities[0][5]));
      const chosen = cityKey(city) === selected, aside = country && city[0] !== country;
      dots.push({a,b,r,city,aside});
      ctx.globalAlpha = aside ? .3 : 1;
      ctx.beginPath();
      ctx.arc(a,b,r,0,Math.PI*2);
      ctx.fillStyle = chosen ? "#81c5ff" : "#37e4b79c";
      ctx.fill();
      ctx.strokeStyle = "#76fdd8";
      ctx.stroke();
      if (here.has(cityName(city))) {
        ctx.beginPath();
        ctx.arc(a,b,Math.max(1.5,r*.4),0,Math.PI*2);
        ctx.fillStyle = "#fff";
        ctx.fill();
      }
      if (chosen) {
        ctx.beginPath();
        ctx.arc(a,b,r+4,0,Math.PI*2);
        ctx.strokeStyle = "#b8dfff";
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    if (zoom >= 2.5) {
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.lineWidth = 3;
      ctx.strokeStyle = "#090c10";
      ctx.fillStyle = "#e6f4ff";
      const boxes = [];
      for (const dot of dots) {
        const {a,b,r,city} = dot;
        if (dot.aside) continue;
        const length = ctx.measureText(city[1]).width;
        const left = a+r+length+8 < w ? a+r+4 : a-r-4-length;
        if (b < 9 || b > h-9 || left < 0 || (left+length > w-52 && b < 128)) continue;
        if (boxes.some(([x1,x2,y])=>Math.abs(b-y)<16 && left<x2 && left+length>x1)) continue;
        if (dots.some(d=>Math.abs(d.b-b)<d.r+6 && d.a+d.r>left && d.a-d.r<left+length)) continue;
        dot.label = [left-4,left+length+4,b];
        boxes.push(dot.label);
        ctx.strokeText(city[1],left,b+4);
        ctx.fillText(city[1],left,b+4);
      }
    }
    describe();
  }

  // The city under the cursor, next to its point.
  function describe() {
    const dot = focus && dots.find(d => d.city === focus);
    tip.hidden = !dot;
    if (!dot) return;
    const [,,,, count, seconds, ping] = focus, here = present().get(cityName(focus));
    const known = new Map(report.players.map(([id,name]) => [id,name]));
    const roster = report.rosters[report.cities.indexOf(focus)].map(([id]) => known.get(id)).filter(Boolean);
    const few = people => people.slice(0,5).join(", ") + (people.length > 5 ? tr(" и ещё ") + (people.length-5) : "");
    tip.replaceChildren(node("b", cityName(focus)),
      node("div", tr("Игроков ") + count + " · " + duration(seconds) + tr(" · пинг ") + fmt(ping,0,tr(" мс"))),
      ...(roster.length ? [node("div", few(roster))] : []),
      ...(here ? [node("div", tr("Сейчас на сервере: ") + few(here), "here")] : []));
    const right = dot.a > map.clientWidth/2, low = dot.b > map.clientHeight/2;
    tip.style.left = right ? "auto" : dot.a + dot.r + 8 + "px";
    tip.style.right = right ? map.clientWidth - dot.a + dot.r + 8 + "px" : "auto";
    tip.style.top = low ? "auto" : dot.b + 8 + "px";
    tip.style.bottom = low ? map.clientHeight - dot.b + 8 + "px" : "auto";
  }

  function hit(ev) {
    const d = dot => Math.hypot(ev.offsetX-dot.a, ev.offsetY-dot.b), reach = ev.pointerType === "mouse" ? 5 : 12;
    const near = dots.filter(dot=>d(dot)<=dot.r+reach).sort((a,b)=>d(a)-d(b))[0];
    return near?.city ?? dots.find(({label}) => label && ev.offsetX >= label[0] &&
      ev.offsetX <= label[1] && Math.abs(ev.offsetY-label[2]) <= 8)?.city;
  }
  // Coordinates use fractions of the canvas, independent of pixel density.
  const pointers = new Map();
  let dragged = false, origin;
  function position(ev) {
    const box = map.getBoundingClientRect();
    return [(ev.clientX-box.left)/box.width, (ev.clientY-box.top)/box.height];
  }
  function gesture() {
    const [a,b] = pointers.values();
    if (!b) return {center:a, gap:1};
    return {center:[(a[0]+b[0])/2,(a[1]+b[1])/2],
      gap: Math.max(1,Math.hypot((a[0]-b[0])*map.clientWidth,(a[1]-b[1])*map.clientHeight))};
  }
  map.onpointerdown = ev => {
    if (ev.button !== 0 || pointers.size >= 2) return;
    if (!pointers.size) {
      dragged = false;
      origin = [ev.clientX,ev.clientY];
    } else dragged = true;
    pointers.set(ev.pointerId, position(ev));
    map.setPointerCapture(ev.pointerId);
  };
  map.onpointermove = ev => {
    if (!pointers.has(ev.pointerId)) {
      if (pointers.size || ev.pointerType !== "mouse") return;
      focus = hit(ev);
      map.style.cursor = focus ? "pointer" : "";
      describe();
      return;
    }
    if (!dragged && Math.hypot(ev.clientX-origin[0],ev.clientY-origin[1]) < 4) return;
    dragged = true;
    const before = gesture();
    pointers.set(ev.pointerId,position(ev));
    const after = gesture();
    transform(after.gap/before.gap, before.center, after.center);
  };
  map.onpointerup = ev => {
    if (!pointers.delete(ev.pointerId) || dragged) return;
    const city = hit(ev);
    if (city) selectCity(city);
  };
  map.onpointerleave = () => {
    focus = null;
    describe();
  };
  map.onpointercancel = map.onlostpointercapture = ev => pointers.delete(ev.pointerId);
  map.addEventListener("wheel", ev => {
    if (!ev.deltaY || (zoom === 1 && ev.deltaY > 0)) return;
    ev.preventDefault();
    const delta = ev.deltaMode === 0 ? ev.deltaY : ev.deltaY*30;
    transform(Math.exp(-clamp(delta,-200,200)*.0015),position(ev));
  }, {passive:false});
  map.ondblclick = ev => transform(ZOOM_STEP**2,position(ev));
  $("zoomIn").onclick = () => transform(ZOOM_STEP);
  $("zoomOut").onclick = () => transform(1/ZOOM_STEP);
  $("zoomReset").onclick = () => go("world");
  for (const button of $("region").children) button.onclick = () => go(button.value);
  map.onkeydown = ev => {
    const moves = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
    if (ev.key === "+" || ev.key === "=") transform(ZOOM_STEP);
    else if (ev.key === "-") transform(1/ZOOM_STEP);
    else if (ev.key === "Home") go("players");
    else if (Object.hasOwn(moves,ev.key)) {
      const [x,y] = moves[ev.key];
      view(zoom, [center[0]+x*.1/zoom, center[1]+y*.1/zoom]);
    } else return;
    ev.preventDefault();
  };
  // The canvas has no size while its tab is hidden: a chosen region is fitted when it opens.
  const refit = () => preset ? go(preset) : map.clientWidth && view(zoom, center);
  window.addEventListener("resize", refit);
  function widen(wide) {
    $("atlas").classList.toggle("big", wide);
    $("mapWide").setAttribute("aria-pressed", String(wide));
  }
  $("mapWide").onclick = () => {
    const wide = !$("atlas").classList.contains("big");
    widen(wide);
    save("mapWide", wide);
    refit();
  };
  widen(saved("mapWide") === true);

  const sortUnique = sorting("uniqueSort", uniquePlayers);
  function uniquePlayers() {
    if (!report) return;
    const term = $("uniqueSearch").value.trim().toLocaleLowerCase(LANG);
    const rows = sortUnique(report.players.map(([id,name,days,seconds,ping,last,place]) =>
      ({id,name,days,seconds,ping,last,place:place === "??" ? null : place}))
      .filter(p => [p.id,p.name,p.place].some(s => s?.toLocaleLowerCase(LANG).includes(term))));
    show("uniqueCount", term ? rows.length + tr(" из ") + report.players.length : rows.length);
    $("uniqueRows").replaceChildren();
    rows.forEach((p,i) => {
      const line = row("uniqueRows", [i+1,"","",p.place || "—",p.days,duration(p.seconds),fmt(p.ping,0,tr(" мс")),""]);
      line.cells[1].append(nick(p.name, p.id));
      // Several cities of the last day are listed together, a country alone has no point.
      if (p.place) line.cells[3].replaceChildren(...p.place.split(" / ").flatMap((name,i) =>
        [i ? " / " : "", name.includes(", ") ? cityLink(name, p.id) : name]));
      line.cells[2].append(account(p.id));
      line.cells[6].classList.toggle("warn", p.ping >= HIGH_PING);
      line.dataset.id = p.id;
      line.dataset.last = p.last;
    });
    if (!rows.length) row("uniqueRows",[term ? tr("Ничего не найдено") : tr("За период нет игроков")],true);
    whoIsHere();
  }
  function whoIsHere() {
    for (const line of $("uniqueRows").querySelectorAll("[data-id]")) {
      const here = onlineNow.has(line.dataset.id), text = here ? tr("Сейчас на сервере") : utcDay(line.dataset.last);
      if (line.cells[7].textContent !== text) line.cells[7].textContent = text;
      line.cells[7].classList.toggle("here", here);
    }
  }
  document.addEventListener("online", () => {
    whoIsHere();
    paint();
  });

  // One period for all tabs.
  const copies = [$("uniqueDays"), $("statDays")];
  async function load() {
    clearTimeout(timer);
    const period = $("days").value;
    for (const select of copies) select.value = period;
    if (drawn !== period) $("statBody").classList.add("loading");
    $("download").hidden = true;
    try {
      if (!world) world = (await (await fetch("/world.json")).json())
        .map(poly => poly.map(([lon,lat]) => project(lat,lon)));
      const response = await fetch("/geography?" + period);
      const data = await response.json();
      if (period !== $("days").value) return;
      if (!data) throw Error();
      for (const cc of data.allowed || []) data.countries[cc] ??= [0,0,null,0];
      report = data;
      focus = null;
      $("download").href = "/statistics.csv?" + period + "&" + LANG;
      $("download").hidden = false;
      uniquePlayers();
      rank();
      lists();
      // Later updates of the same period leave the map where it is.
      if (drawn !== period && preset) go(preset);
      else paint();
      drawn = period;
      document.dispatchEvent(new CustomEvent("report", {detail:data}));
      show("geoStatus", tr("За ") + data.days + tr(" дн., дни по UTC.") +
        (data.sampling === false ? tr(" Нет свежей выборки геоблока.") : ""));
    } catch {
      if (period !== $("days").value) return;
      report = drawn = null;
      ctx.clearRect(0,0,map.clientWidth,map.clientHeight);
      dots = [];
      describe();
      lists();
      $("uniqueRows").replaceChildren();
      show("distance","");
      show("uniqueCount","—");
      row("uniqueRows",[tr("Статистика временно недоступна")],true);
      show("geoStatus",tr("Статистика временно недоступна"));
      document.dispatchEvent(new CustomEvent("report", {detail:null}));
    } finally {
      if (period === $("days").value) timer = setTimeout(load,60000);
    }
  }
  const days = saved("days");
  if (Array.from($("days").options).some(o => o.value === days)) $("days").value = days;
  for (const select of copies) select.replaceChildren(...Array.from($("days").options,o=>o.cloneNode(true)));
  $("uniqueSearch").oninput = uniquePlayers;
  for (const select of [$("days"), ...copies]) select.onchange = ev => {
    $("days").value = ev.target.value;
    save("days", ev.target.value);
    load();
  };
  load();
})();
