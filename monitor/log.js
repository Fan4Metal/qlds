"use strict";
/* The end of the log of a game server and the logs saved when it crashed. The service on the host
   reads them without passwords and addresses, the page asks for the text until it is there. */
const logView = $("log");
const LOG_TROUBLE = /error|warning|fail|exception|traceback|signal caught|fatal|segmentation|crashed at/i;
// The server of the dialog, its lines as [time, text], the request in progress.
let logPort = null, logLines = [], logAsked = null, logCrashes = "";

const logServer = () => latest.servers.find(s => s.port === logPort);

function logParse(text) {
  return text.split("\n").map(line => {
    const [, time, rest] = line.match(/^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)[.\d]*Z (.*)$/) || [];
    return [time ? new Date(time + "Z") : null, (rest ?? line).replace(/\^[0-7]/g, "")];
  }).filter(([, line]) => line.trim());
}

function logDraw(bottom) {
  const words = $("logSearch").value.trim().toLowerCase(), only = $("logOnly").checked;
  const found = logLines.filter(([, line]) => (!words || line.toLowerCase().includes(words)) && (!only || LOG_TROUBLE.test(line)));
  $("logText").replaceChildren(...found.map(([time, line]) => {
    const row = node("div", "", LOG_TROUBLE.test(line) ? "warn" : ""), when = node("time", time ? clock(time / 1000) : "");
    if (time) when.title = stamp(time / 1000);
    row.append(when, node("span", line));
    return row;
  }));
  if (logLines.length) show("logCount", found.length === logLines.length ? tr("Строк: ") + fmt(found.length) : tr`Найдено строк: ${fmt(found.length)} из ${fmt(logLines.length)}`);
  // What happened last is at the end.
  if (bottom) $("logText").scrollTop = $("logText").scrollHeight;
}

function logChoices(chosen) {
  const crashes = logServer()?.control?.crashes || [];
  logCrashes = JSON.stringify(crashes);
  $("logWhich").replaceChildren(new Option(tr("Последние строки"), ""), ...crashes.map(({name, time}) => new Option(tr("Падение ") + stamp(time), name)));
  $("logWhich").value = chosen;
  if ($("logWhich").selectedIndex < 0) $("logWhich").value = "";
}

function logNote(text, warn = true) {
  show("logNote", text);
  $("logNote").className = warn ? "warn" : "";
}

async function logLoad() {
  const request = logAsked = newPassword(), crash = $("logWhich").value, end = Date.now() + 15000;
  logNote(tr("Загрузка…"), false);
  $("logRefresh").disabled = true;
  let answer = null;
  try {
    while (!answer && Date.now() < end) {
      // Asked again: the service reads one log at a time.
      const res = await command("server", "log " + JSON.stringify({...(crash ? {crash} : {port:logPort}), request}));
      if (!res.ok) throw Error(res.status);
      for (let i = 0; i < 8 && !answer; i++) {
        await new Promise(done => setTimeout(done, 300));
        if (request !== logAsked || !logView.open) return;
        const log = await fetch("/log?" + request, {signal:AbortSignal.timeout(5000)});
        if (log.ok) answer = await log.json();
      }
    }
  } catch { /* Told below. */ }
  if (request !== logAsked) return;
  logAsked = null;
  $("logRefresh").disabled = false;
  logLines = logParse(answer?.text || "");
  show("logCount", "");
  logNote(!answer ? tr("Служба управления не ответила") : answer.error ? tr("Не получилось: ") + answer.error : logLines.length ? "" : tr("Журнал пуст."));
  show("logDenied", answer?.denied > 9 ? tr`Отказов во входе к статистике или rcon: ${fmt(answer.denied)}, эти строки скрыты. Обычно это QLStats: он пробует каждый публичный сервер, даже если пароль статистики ему не давали.` : "");
  logDraw(true);
}

// With the time of a crash, its own log if that is still there.
function openLog(port, crashed = null) {
  logPort = port;
  logLines = [];
  $("logSearch").value = "";
  $("logOnly").checked = false;
  show("logTitle", tr("Журнал · ") + serverName(port));
  show("logDenied", "");
  show("logCount", "");
  logChoices(logServer()?.control?.crashes?.find(({time}) => time === crashed)?.name ?? "");
  logDraw();
  if ($("launch").open) $("launch").close();
  logView.showModal();
  logLoad();
}

function logState() {
  if (!logView.open) return;
  const s = logServer();
  if (!s) return logView.close();
  if (s.control && JSON.stringify(s.control.crashes) !== logCrashes) logChoices($("logWhich").value);
}

$("logClose").onclick = () => logView.close();
logView.onclick = ev => { if (ev.target === logView) logView.close(); };
logView.onclose = () => { logAsked = null; };
$("logWhich").onchange = $("logRefresh").onclick = logLoad;
$("logSearch").oninput = $("logOnly").onchange = () => logDraw(true);
