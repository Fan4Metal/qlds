"use strict";
/* Connecting a Telegram bot. The token goes to the server once and never comes back.
   The chat is the one that sends the bot the code shown here. */
const botView = $("bot");
let botState = null, botTimer = null;
// How many messages had been tried when a test was asked for.
let botTested = null;

// The line on the events tab, from the data of the page.
function telegramState(data) {
  show("telegramState", tr("Уведомления в Telegram ") + (data.telegram_error ? tr("не работают: ") + data.telegram_error :
    data.telegram ? tr("включены") : tr("не настроены")));
  $("telegramState").className = data.telegram_error ? "warn" : "";
  show("botOpen", data.telegram || data.telegram_error ? tr("Настроить") : tr("Подключить"));
}

function botNote(text, warn = false) {
  show("botNote", text);
  $("botNote").className = warn ? "warn" : "";
}

const botToken = () => $("botToken").value.trim();
const botName = () => $("botName").value.trim().replace(/\s+/g, " ");

function botCheck() {
  if (!botState) return;
  const token = botToken(), good = /^\d+:[\w-]{30,}$/.test(token);
  show("botHint", token && !good ? tr("Токен выглядит как 123456789:AAE…, скопируйте его целиком") : "");
  $("botToken").setAttribute("aria-invalid", String(!!token && !good));
  $("botSave").disabled = botState.connected ? botName() === botState.name : !good;
}

function botShow() {
  const {fixed, connected, bot, chat, name, error, failure, pending, attempts} = botState;
  $("botFixed").hidden = !fixed;
  $("botForm").hidden = !!pending || (fixed && !connected);
  $("botSteps").hidden = $("botTokenField").hidden = fixed || connected;
  $("botNameField").hidden = $("botSave").hidden = fixed;
  $("botTest").hidden = !connected;
  $("botRemove").hidden = !connected || fixed;
  show("botSave", connected ? tr("Сохранить имя") : tr("Подключить"));
  show("botNow", !connected || pending ? "" : bot ? tr`Подключён @${bot}, сообщения идут в чат «${chat}».` : tr("Бот подключён."));
  show("botError", pending ? "" : failure === "expired" ? tr("Время вышло, бот не дождался команды. Подключите его ещё раз.") :
    failure ? tr("Бот не подключён: ") + failure : error ? tr("Последняя ошибка: ") + error : "");
  $("botLink").hidden = !pending;
  if (pending) {
    const ready = !!pending.bot;
    $("botChoose").hidden = !ready;
    if (ready) {
      $("botPrivate").href = `https://t.me/${pending.bot}?start=${pending.code}`;
      $("botGroup").href = `https://t.me/${pending.bot}?startgroup=${pending.code}`;
      show("botCode", `/start@${pending.bot} ${pending.code}`);
    }
    show("botWait", ready ? tr("Жду команду, осталось ") + timeLeft(pending.left) : tr("Проверяю токен…"));
    show("botTrouble", pending.error ? tr("Telegram не отвечает серверу: ") + pending.error : "");
  }
  if (botTested != null && attempts > botTested) {
    botTested = null;
    botNote(error ? tr("Сообщение не доставлено") : tr("Сообщение отправлено"), !!error);
  }
  botCheck();
}

async function botLoad() {
  clearTimeout(botTimer);
  try {
    const res = await fetch("/telegram", {signal: AbortSignal.timeout(5000)});
    if (!res.ok) throw Error(res.status);
    const before = botState;
    botState = await res.json();
    // Keep what is being typed.
    if (!before || before.name !== botState.name || before.connected !== botState.connected) {
      if (!before || botState.connected) $("botName").value = botState.name;
    }
    if (before?.pending && botState.connected && !botState.pending && !botState.failure) botNote(tr("Готово, бот подключён"));
    botShow();
  } catch {
    botNote(tr("Нет связи с панелью"), true);
  } finally {
    clearTimeout(botTimer);
    if (botView.open) botTimer = setTimeout(botLoad, 1500);
  }
}

async function botSend(request) {
  botNote("");
  try {
    const res = await command("telegram", JSON.stringify(request));
    if (!res.ok) throw Error(res.status);
    if (request.token) $("botToken").value = "";
    if ("name" in request && !request.token) botNote(tr("Имя сохранено"));
  } catch {
    botTested = null;
    botNote(tr("Не удалось выполнить запрос"), true);
  }
  await botLoad();
  refresh();
}

$("botOpen").onclick = () => {
  botState = botTested = null;
  $("botToken").value = "";
  botNote("");
  for (const id of ["botFixed", "botForm", "botLink"]) $(id).hidden = true;
  for (const id of ["botNow", "botError"]) show(id, "");
  botView.showModal();
  botLoad();
};
$("botClose").onclick = () => botView.close();
$("botToken").oninput = $("botName").oninput = botCheck;
$("botForm").onsubmit = ev => {
  ev.preventDefault();
  if ($("botSave").disabled || $("botSave").hidden) return;
  botSend(botState.connected ? {name:botName()} : {token:botToken(), name:botName()});
};
$("botTest").onclick = () => {
  const before = botState.attempts;
  botSend({test:true});
  botTested = before;
};
$("botRemove").onclick = () => {
  if (confirm(tr("Отключить уведомления? Токен будет удалён с сервера, бот в Telegram останется."))) botSend({remove:true});
};
$("botCancel").onclick = () => botSend({cancel:true});
