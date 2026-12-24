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
  let world, report, dots = [], sites = [], europe = false, focus, timer;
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
    const candidates = new Map(presets.map(site=>[site[0],site]));
    for (const [cc,name,lat,lon] of cities.slice(0,100)) {
      if (!candidates.has(name)) candidates.set(name + ", " + cc, [name + ", " + cc,lat,lon]);
    }
    sites = [...candidates.values()].map(([name,lat,lon]) => {
      const km = cities.reduce((sum,c) => sum + c[5]*distance(lat,lon,c[2],c[3]),0);
      return {name,lat,lon,km:weight ? km/weight : null};
    }).sort((a,b)=>a.km-b.km);
    $("target").replaceChildren(...sites.map(s=>new Option(s.name + " · " + fmt(s.km,0," км"),s.name)));
    if (sites.some(s=>s.name === selected)) $("target").value = selected;
    show("distance", weight ? "Минимум среди площадок — " + sites[0].name + ". Среднее расстояние взвешено по времени в игре. Это не прогноз пинга." :
      "Пока нет игрового времени с координатами.");
    $("target").disabled = !weight;
  }

  function describe(city) {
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
    const [west,north,width,height] = europe ? [-14,72,84,38] : [-180,90,360,180];
    const x = lon => (lon-west)/width*w;
    const y = lat => (north-lat)/height*h;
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
      ctx.fillStyle = "#37e4b79c";
      ctx.fill();
      ctx.strokeStyle = "#76fdd8";
      ctx.stroke();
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
    focus = hit?.city;
    describe(focus);
  }
  map.onpointermove = map.onclick = inspect;
  $("target").onchange = paint;
  window.addEventListener("resize",paint);
  for (const b of $("region").children) b.onclick = () => {
    europe = b === $("region").lastElementChild;
    for (const other of $("region").children) other.setAttribute("aria-pressed", String(b === other));
    focus = null;
    paint();
  };

  async function load() {
    clearTimeout(timer);
    const period = $("days").value;
    try {
      if (!world) world = await (await fetch("/world.json")).json();
      const response = await fetch("/geography?" + period);
      const data = await response.json();
      if (period !== $("days").value) return;
      if (!data) throw Error();
      report = data;
      focus = null;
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
      show("geoStatus", data.days + " дн. UTC · В списке — страны из geoblock.conf, без исключений. " +
        (data.sampling ? "" : "Нет свежей выборки геоблока. ") +
        "* UDP DROP — сумма минутных выборок адресов, возможны повторы и подмена IP. На карте только игроки, без зрителей. Контуры Natural Earth.");
    } catch {
      show("geoStatus","Статистика временно недоступна");
    } finally {
      if (period === $("days").value) timer = setTimeout(load,60000);
    }
  }
  $("days").onchange = load;
  load();
})();
