"use strict";
/* The geo-block: its state above the map and the form with the open countries. The service on
   the host writes the choice down, loads the lists of addresses and sets the rules. */
const geoView = $("geo");
// The countries that have lists of addresses, and the choice of geoblock.conf in the project.
const GEO_ALL = ("AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BW BY BZ CA CD CF CG CH " +
  "CI CK CL CM CN CO CR CU CV CW CY CZ DE DJ DK DM DO DZ EC EE EG ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GT GU " +
  "GW GY HK HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD " +
  "ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PR PS PT PW PY " +
  "QA RE RO RS RU RW SA SB SC SD SE SG SI SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG US UY UZ VA " +
  "VC VE VG VI VN VU WF WS YE YT ZA ZM ZW").toLowerCase().split(" ");
const GEO_EUROPE = ("AD AL AT BA BE BG BY CH CY CZ DE DK EE ES FI FO FR GB GG GI GR HR HU IE IM IS IT JE LI LT LU LV MC MD ME MK MT NL NO PL PT " +
  "RO RS RU SE SI SK SM UA VA").toLowerCase().split(" ");
const GEO_BYTES = 4500;
// The state from the form of the service, the chosen countries, {country: players in 90 days}
// and the request without an answer yet: {request, time, refresh}.
let geoKnown = null, geoChosen = new Set(), geoPlayers = {}, geoAsked = null;
// The table of the countries is loaded again when this changes.
let geoShown = null;

const geoName = code => regionName(code.toUpperCase());
const geoList = codes => codes.slice(0, 6).map(geoName).join(", ") + (codes.length > 6 ? tr` и ещё ${codes.length - 6}` : "");

function geoProgress({refresh, on, ready, total}) {
  return !on ? tr("Выключается…") : ready < total ? tr`Загружаются списки адресов: ${ready} из ${total}` :
    refresh ? tr("Списки обновляются…") : tr("Включаются правила…");
}

// The first line that is not an address, or nothing. The service checks them again.
function geoMistake(text) {
  if (new TextEncoder().encode(text).length > GEO_BYTES) return tr("Список слишком длинный");
  const lines = text.split("\n").map(line => line.replace(/#.*/, "").replace(/\s/g, ""));
  const wrong = lines.findIndex(line => {
    if (!line) return false;
    const [address, size, more] = line.split("/"), six = address.includes(":");
    const known = six ? /^[0-9a-f:]{2,39}$/i.test(address) : /^\d{1,3}(\.\d{1,3}){3}$/.test(address) && address.split(".").every(part => part <= 255);
    return !known || more != null || size != null && !(/^\d{1,3}$/.test(size) && size >= (six ? 16 : 8) && size <= (six ? 128 : 32));
  });
  return wrong < 0 ? "" : tr("Это не адрес и не сеть: ") + lines[wrong].slice(0, 45);
}

function geoCheck() {
  const on = $("geoOn").checked, mistake = $("geoAllow").disabled ? "" : geoMistake($("geoAllow").value);
  const busy = !!geoAsked || !!latest.geoblock?.busy;
  const closed = Object.keys(geoPlayers).filter(code => !geoChosen.has(code)).sort((a, b) => geoPlayers[b] - geoPlayers[a]);
  show("geoCount", geoChosen.size ? tr("Открыто стран: ") + geoChosen.size : tr("Выберите хотя бы одну страну"));
  $("geoCount").className = geoChosen.size ? "" : "warn";
  show("geoClosed", on && closed.length ? tr("Закрыты, хотя оттуда играли за 90 дней: ") +
    closed.slice(0, 6).map(code => geoName(code) + " (" + geoPlayers[code] + ")").join(", ") + (closed.length > 6 ? tr` и ещё ${closed.length - 6}` : "") + "." : "");
  show("geoMistake", mistake);
  $("geoSave").disabled = busy || !geoChosen.size || !!mistake;
  $("geoRefresh").disabled = busy;
  return !$("geoSave").disabled;
}

function geoRows() {
  const words = $("geoSearch").value.trim().toLowerCase(), which = $("geoFilter").value;
  const listed = [...new Set([...GEO_ALL, ...geoChosen])].map(code => [code, geoName(code)])
    .filter(([code, name]) => (name.toLowerCase().includes(words) || code === words) &&
      (which === "all" || (which === "open" ? geoChosen.has(code) : code in geoPlayers)))
    .sort((a, b) => a[1].localeCompare(b[1], LOCALE));
  $("geoRows").replaceChildren(...listed.map(([code, name]) => {
    const label = node("label", ""), box = document.createElement("input");
    box.type = "checkbox";
    box.value = code;
    box.checked = geoChosen.has(code);
    label.append(box, node("span", name), node("small", geoPlayers[code] ?? ""));
    return label;
  }));
  if (!listed.length) $("geoRows").append(node("p", tr("Таких стран нет")));
}

function geoNote(text, warn = true) {
  show("geoNote", text);
  $("geoNote").className = warn ? "warn" : "";
}

async function geoLoad() {
  const res = await fetch("/geoblock", {signal:AbortSignal.timeout(5000)});
  if (!res.ok) throw Error(res.status);
  geoKnown = await res.json();
  show("geoLists", !geoKnown.on ? "" : (geoKnown.updated ? tr("Списки адресов стран от ") +
    new Date(geoKnown.updated * 1000).toLocaleDateString(LOCALE, {day:"numeric", month:"long"}) + "." : "") + tr(" Обновляются сами раз в неделю."));
  $("geoRefresh").parentElement.hidden = !geoKnown.on;
}

async function openGeo() {
  try {
    await geoLoad();
  } catch {
    return alert(tr("Не удалось прочитать настройки геоблока"));
  }
  geoChosen = new Set(geoKnown.countries);
  geoPlayers = {};
  geoAsked = null;
  $("geoOn").checked = !!geoKnown.on;
  $("geoSample").checked = geoKnown.sample;
  $("geoAllow").value = geoKnown.allow ?? tr("Список слишком длинный для панели, он в файле geoblock/allow.txt на хосте");
  $("geoAllow").disabled = geoKnown.allow == null;
  $("geoSearch").value = "";
  $("geoFilter").value = "all";
  geoNote("");
  geoRows();
  geoCheck();
  geoView.showModal();
  // Only a hint: the form works without it.
  try {
    const {countries} = await (await fetch("/geography?90")).json();
    geoPlayers = Object.fromEntries(Object.entries(countries).filter(([code, [count]]) => count && code !== "??").map(([code, [count]]) => [code.toLowerCase(), count]));
  } catch { return; }
  geoRows();
  geoCheck();
}

async function askGeo(what) {
  geoAsked = {request:newPassword(), time:Date.now(), refresh:!!what.refresh};
  geoNote("");
  geoCheck();
  try {
    const res = await command("server", "geoblock " + JSON.stringify({...what, request:geoAsked.request}));
    if (!res.ok) throw Error(res.status);
  } catch {
    geoAsked = null;
    geoNote(tr("Служба управления не ответила"));
    geoCheck();
  }
  refresh();
}

// The line above the map.
function geoLine(state) {
  $("geoLine").hidden = !state;
  if (!state) return;
  const {on, count, busy, missing} = state;
  show("geoState", tr("Геоблок: ") + (busy ? geoProgress(busy) : on ? tr("включён, открыто стран: ") + count :
    on === false ? tr("выключен, вход открыт всем") : tr("состояние неизвестно")));
  $("geoState").className = on && !busy ? "on" : "";
  show("geoMissing", on && !busy && missing.length ? tr("Нет списков адресов, вход оттуда закрыт: ") + geoList(missing) + tr(". Сохраните настройки ещё раз.") : "");
}

function geoState(data) {
  const state = data.geoblock;
  geoLine(state);
  const shown = JSON.stringify([state?.on, state?.count, !!state?.busy, state?.answer]);
  if (geoShown !== null && geoShown !== shown && !state?.busy) document.dispatchEvent(new Event("geoblock"));
  geoShown = shown;
  if (!geoView.open) return;
  if (!state) return geoView.close();
  if (state.busy) geoNote(geoProgress(state.busy), false);
  if (geoAsked && state.answer?.request === geoAsked.request) {
    const {refresh:refreshed} = geoAsked;
    geoAsked = null;
    if (state.answer.error) geoNote(tr("Не получилось: ") + state.answer.error);
    else if (!refreshed) return geoView.close();
    else {
      geoNote(tr("Списки обновлены"), false);
      geoLoad().catch(() => {});
    }
  } else if (geoAsked && !state.busy && Date.now() - geoAsked.time > 15000) {
    geoAsked = null;
    geoNote(tr("Служба управления не ответила"));
  }
  geoCheck();
}

$("geoOpen").onclick = openGeo;
$("geoClose").onclick = $("geoCancel").onclick = () => geoView.close();
$("geoForm").oninput = ev => {
  if (ev.target.closest("#geoRows")) geoChosen[ev.target.checked ? "add" : "delete"](ev.target.value);
  else if (ev.target === $("geoSearch") || ev.target === $("geoFilter")) geoRows();
  geoCheck();
};
for (const button of $("geoAll").children) button.onclick = () => {
  if (button.value === "europe") geoChosen = new Set(GEO_EUROPE);
  else for (const box of $("geoRows").querySelectorAll("input")) geoChosen[button.value === "all" ? "add" : "delete"](box.value);
  geoRows();
  geoCheck();
};
// Enter there is not "Save".
$("geoSearch").onkeydown = ev => { if (ev.key === "Enter") ev.preventDefault(); };
$("geoRefresh").onclick = () => askGeo({refresh:true});
$("geoForm").onsubmit = ev => {
  ev.preventDefault();
  if (geoCheck()) askGeo({on:$("geoOn").checked, countries:[...geoChosen].sort().join(" "), sample:$("geoSample").checked,
    ...($("geoAllow").disabled ? {} : {allow:$("geoAllow").value})});
};
