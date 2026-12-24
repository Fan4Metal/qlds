"use strict";
(() => {
  const map = $("map");
  const ctx = map.getContext("2d");
  const names = new Intl.DisplayNames("ru", {type:"region"});
  const presets = [
    ["Москва",55.75,37.62], ["Санкт-Петербург",59.94,30.31], ["Екатеринбург",56.84,60.61],
    ["Новосибирск",55.03,82.92], ["Варшава",52.23,21.01], ["Франкфурт",50.11,8.68],
    ["Хельсинки",60.17,24.94], ["Амстердам",52.37,4.90], ["Стамбул",41.01,28.98],
    ["Алматы",43.24,76.95]
  ];
  let world, report, dots = [], sites = [], focus, timer;
  let zoom = 1, centerLon = 0, centerLat = 0;
  const rad = n => n * Math.PI / 180;
  function distance(lat, lon, a, b) {
    const h = Math.sin(rad(a-lat)/2)**2 +
      Math.cos(rad(lat))*Math.cos(rad(a))*Math.sin(rad(b-lon)/2)**2;
    return 12742 * Math.asin(Math.sqrt(Math.min(1,h)));
  }
  function rank() {
    const selected = $("target").value;
    const cities = report.cities;
    const weight = cities.reduce((sum,c) => sum+c[5],0);
    // GeoIP often names a district or a suburb: the big city stands for them.
    const near = cities.slice(0,100).filter(c =>
      !presets.some(([,lat,lon]) => distance(lat,lon,c[2],c[3]) < 50));
    sites = [...presets, ...near.map(([cc,name,lat,lon]) => [name + ", " + cc,lat,lon])].map(([name,lat,lon]) => {
      const km = cities.reduce((sum,c) => sum + c[5]*distance(lat,lon,c[2],c[3]),0);
      return {name,lat,lon,km:weight ? km/weight : null};
    }).sort((a,b)=>a.km-b.km);
    $("target").replaceChildren(...sites.map(s=>new Option(s.name + " · " + fmt(s.km,0," км"),s.name)));
    if (sites.some(s=>s.name === selected)) $("target").value = selected;
    $("target").disabled = !weight;
    compare();
  }
  function compare() {
    const best = sites[0], site = sites[$("target").selectedIndex];
    show("distance", site?.km == null ? "Пока нет игрового времени с координатами." :
      "Среднее расстояние до игроков: " + fmt(site.km,0," км") + ". Ближе всего — " + best.name +
      (site === best ? "." : ", " + fmt(best.km,0," км") + "."));
  }

  let selected = "";
  const cityKey = city => JSON.stringify(city.slice(0,4));

  // Players last seen before the panel kept Steam IDs have a short local code.
  function account(id) {
    if (!/^[0-9]{17}$/.test(id)) return id;
    const link = node("a", id);
    link.href = "https://steamcommunity.com/profiles/" + id;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.title = "Профиль Steam";
    return link;
  }

  function renderCity() {
    const index = report ? report.cities.findIndex(city=>cityKey(city) === selected) : -1;
    const city = report?.cities[index];
    if (!city) selected = "";
    $("citySelect").value = selected;
    $("cityPanel").hidden = !city;
    $("countryPanel").hidden = !!city;
    $("cityRows").replaceChildren();
    if (!city) return;
    show("cityTitle", city[1] + ", " + city[0] + " · " + city[4]);
    const players = new Map(report.players.map(([id,name])=>[id,name]));
    for (const [id,days,seconds,ping] of report.rosters[index]) {
      const row = $("cityRows").insertRow();
      const nickname = row.insertCell();
      nickname.textContent = players.get(id) || "—";
      const code = document.createElement("small");
      code.append(account(id));
      nickname.append(code);
      row.insertCell().textContent = days;
      row.insertCell().textContent = duration(seconds);
      row.insertCell().textContent = fmt(ping,0," мс");
    }
  }

  function selectCity(key) {
    selected = key;
    focus = null;
    renderCity();
    $("cityPanel").querySelector(".scroll").scrollTop = 0;
    paint();
  }

  $("clearCity").onclick = () => selectCity("");
  $("citySelect").onchange = ev => {
    const city = report?.cities.find(c=>cityKey(c) === ev.target.value);
    if (city) view(Math.max(zoom, 4),city[3],city[2]);
    selectCity(ev.target.value);
  };

  function duration(seconds) {
    if (seconds < 60) return fmt(Math.floor(seconds),0," с");
    return Math.floor(seconds/3600) + " ч " + Math.floor(seconds%3600/60) + " мин";
  }

  function describe(city) {
    city ??= report?.cities.find(c=>cityKey(c) === selected);
    show("city", city ? city[1] + ", " + city[0] + " · игроков " + city[4] + " · " +
      fmt(city[5]/3600,2," ч") + " · пинг " + fmt(city[6],0," мс") :
      "Размер точки — время в игре. Выберите город на карте.");
  }

  function paint() {
    if (!world || !report) return;
    const w = map.clientWidth, h = map.clientHeight;
    map.width = w * devicePixelRatio;
    map.height = h * devicePixelRatio;
    ctx.scale(devicePixelRatio,devicePixelRatio);
    const x = lon => ((lon-centerLon)*zoom/360+.5)*w;
    const y = lat => ((centerLat-lat)*zoom/180+.5)*h;
    ctx.lineWidth = .65;
    ctx.strokeStyle = "#435361";
    ctx.fillStyle = "#21303e";
    for (const poly of world) {
      ctx.beginPath();
      for (const [lon,lat] of poly) ctx.lineTo(x(lon),y(lat));
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
    dots = [];
    for (const city of report.cities) {
      const a = x(city[3]), b = y(city[2]);
      if (a < 0 || a > w || b < 0 || b > h) continue;
      const r = 3 + 9*Math.sqrt(city[5]/Math.max(1,report.cities[0][5]));
      dots.push({a,b,r,city});
      ctx.beginPath();
      ctx.arc(a,b,r,0,Math.PI*2);
      ctx.fillStyle = cityKey(city) === selected ? "#81c5ff" : "#37e4b79c";
      ctx.fill();
      ctx.strokeStyle = "#76fdd8";
      ctx.stroke();
      if (cityKey(city) === selected) {
        ctx.beginPath();
        ctx.arc(a,b,r+4,0,Math.PI*2);
        ctx.strokeStyle = "#b8dfff";
        ctx.stroke();
      }
    }
    if (zoom >= 3) {
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.lineWidth = 3;
      ctx.strokeStyle = "#090c10";
      ctx.fillStyle = "#e6f4ff";
      const boxes = [];
      for (const dot of dots) {
        const {a,b,r,city} = dot;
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
    const site = sites[$("target").selectedIndex];
    if (site && site.km != null) {
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffb13e";
      ctx.strokeRect(x(site.lon)-6,y(site.lat)-6,12,12);
    }
    describe(focus);
  }

  function inspect(ev) {
    const d = dot => Math.hypot(ev.offsetX-dot.a, ev.offsetY-dot.b);
    const hit = dots.filter(dot=>d(dot)<=dot.r+5).sort((a,b)=>d(a)-d(b))[0];
    focus = hit?.city ?? dots.find(({label}) => label && ev.offsetX >= label[0] &&
      ev.offsetX <= label[1] && Math.abs(ev.offsetY-label[2]) <= 8)?.city;
    describe(focus);
    return focus;
  }
  // Coordinates use fractions of the canvas, independent of pixel density.
  const pointers = new Map();
  let dragged = false, origin, frame;
  const clamp = (n, low, high) => Math.min(high, Math.max(low, n));
  function view(z, lon, lat) {
    zoom = clamp(z, 1, 32);
    centerLon = clamp(lon, -180+180/zoom, 180-180/zoom);
    centerLat = clamp(lat, -90+90/zoom, 90-90/zoom);
    $("zoomReset").textContent = fmt(zoom, 1) + "×";
    $("zoomIn").disabled = zoom === 32;
    $("zoomOut").disabled = zoom === 1;
    const [worldButton, europeButton] = $("region").children;
    worldButton.setAttribute("aria-pressed", String(zoom === 1));
    europeButton.setAttribute("aria-pressed", String(zoom === 360/84 && centerLon === 28 && centerLat === 53));
    focus = null;
    if (!frame) frame = requestAnimationFrame(() => { frame = null; paint(); });
  }

  function transform(factor, from = [.5,.5], to = from) {
    const z = clamp(zoom*factor, 1, 32);
    view(z, centerLon + 360*((from[0]-.5)/zoom - (to[0]-.5)/z),
            centerLat - 180*((from[1]-.5)/zoom - (to[1]-.5)/z));
  }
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
      if (!pointers.size && ev.pointerType === "mouse") inspect(ev);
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
    if (pointers.delete(ev.pointerId) && !dragged) {
      const hit = inspect(ev);
      if (hit) selectCity(cityKey(hit));
    }
  };
  map.onpointerleave = () => { if (!pointers.size) describe(null); };
  map.onpointercancel = map.onlostpointercapture = ev => pointers.delete(ev.pointerId);
  map.addEventListener("wheel", ev => {
    if (!ev.deltaY || (zoom === 1 && ev.deltaY > 0)) return;
    ev.preventDefault();
    const delta = ev.deltaMode === 0 ? ev.deltaY : ev.deltaY*30;
    transform(Math.exp(-clamp(delta,-200,200)*.003),position(ev));
  }, {passive:false});
  map.ondblclick = ev => transform(2,position(ev));
  $("zoomIn").onclick = () => transform(1.5);
  $("zoomOut").onclick = () => transform(1/1.5);
  $("zoomReset").onclick = $("region").firstElementChild.onclick = () => view(1,0,0);
  $("region").lastElementChild.onclick = () => view(360/84,28,53);
  map.onkeydown = ev => {
    const moves = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,1],ArrowDown:[0,-1]};
    if (ev.key === "+" || ev.key === "=") transform(1.5);
    else if (ev.key === "-") transform(1/1.5);
    else if (ev.key === "Home") view(1,0,0);
    else if (Object.hasOwn(moves,ev.key)) {
      const [x,y] = moves[ev.key];
      view(zoom, centerLon+x*30/zoom, centerLat+y*15/zoom);
    } else return;
    ev.preventDefault();
  };
  $("target").onchange = () => { compare(); paint(); };
  window.addEventListener("resize",paint);
  view(1,0,0);

  function uniquePlayers() {
    if (!report) return;
    const term = $("uniqueSearch").value.trim().toLocaleLowerCase("ru");
    const rows = report.players.filter(([id,name,,,,,place]) =>
      [id,name,place].some(s => s?.toLocaleLowerCase("ru").includes(term)));
    switch ($("uniqueSort").value) {
      case "last": rows.sort((a,b)=>b[5]-a[5]); break;
      case "days": rows.sort((a,b)=>b[2]-a[2]); break;
      case "name": rows.sort((a,b)=>(a[1]||a[0]).localeCompare(b[1]||b[0],"ru")); break;
    }
    show("uniqueCount", term ? rows.length + " из " + report.players.length : rows.length);
    $("uniqueRows").replaceChildren();
    rows.forEach(([id,name,days,seconds,ping,last,place],i) => {
      const tr = row("uniqueRows", [i+1,name || "—","",place === "??" ? "—" : place,days,
        duration(seconds),fmt(ping,0," мс"),
        new Date(last*86400000).toLocaleDateString("ru-RU",{timeZone:"UTC"})]);
      tr.cells[2].append(account(id));
    });
    if (!rows.length) row("uniqueRows",[term ? "Ничего не найдено" : "За период нет игроков"],true);
  }
  $("uniqueDays").replaceChildren(...Array.from($("days").options,o=>o.cloneNode(true)));
  $("uniqueSearch").oninput = $("uniqueSort").onchange = uniquePlayers;
  $("uniqueDays").onchange = () => {
    $("days").value = $("uniqueDays").value;
    load();
  };
  async function load() {
    clearTimeout(timer);
    const period = $("days").value;
    $("uniqueDays").value = period;
    $("download").hidden = true;
    try {
      if (!world) world = await (await fetch("/world.json")).json();
      const response = await fetch("/geography?" + period);
      const data = await response.json();
      if (period !== $("days").value) return;
      if (!data) throw Error();
      report = data;
      focus = null;
      const cities = [...data.cities].sort((a,b)=>a[1].localeCompare(b[1],"ru"));
      $("citySelect").replaceChildren(new Option("Все города",""),
        ...cities.map(c=>new Option(c[1]+", "+c[0]+" · "+c[4],cityKey(c))));
      renderCity();
      $("download").href = "/statistics.csv?" + period;
      $("download").hidden = false;
      uniquePlayers();
      rank();
      paint();
      $("countries").replaceChildren();
      for (const cc of data.allowed || []) data.countries[cc] ??= [0,0,null,0];
      const rows = Object.entries(data.countries).sort((a,b)=>b[1][1]-a[1][1] || b[1][3]-a[1][3]);
      for (const [cc,[count,seconds,ping,denied]] of rows) {
        const known = /^[A-Z]{2}$/.test(cc);
        row("countries",[known ? names.of(cc) + " · " + cc : "Неизвестно",
          known && data.allowed ? (data.allowed.includes(cc) ? "Да" : "Нет") : "—",
          count,fmt(seconds/3600,2),fmt(ping,0," мс"),denied || "—"]);
      }
      if (!rows.length) row("countries",["За период нет данных"],true);
      show("geoStatus", data.days + " дн. UTC." + (data.sampling === false ? " Нет свежей выборки геоблока." : ""));
    } catch {
      if (period !== $("days").value) return;
      report = null;
      $("download").hidden = true;
      $("citySelect").replaceChildren(new Option("Все города",""));
      renderCity();
      ctx.clearRect(0,0,map.clientWidth,map.clientHeight);
      $("uniqueRows").replaceChildren();
      $("countries").replaceChildren();
      $("target").replaceChildren();
      show("city","");
      show("distance","");
      show("uniqueCount","—");
      row("uniqueRows",["Статистика временно недоступна"],true);
      show("geoStatus","Статистика временно недоступна");
    } finally {
      if (period === $("days").value) timer = setTimeout(load,60000);
    }
  }
  $("days").onchange = load;
  load();
})();
