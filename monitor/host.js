"use strict";
/* The password of the panel, a part of the dialog with the updates. The service on the host writes it. */
const KEY_LENGTH = [16, 128];
let keyAsked = false;

function keyNote(text, warn = true) {
  show("keyNote", text);
  $("keyNote").className = warn ? "warn" : "";
}

function keyCheck() {
  const value = $("keyValue").value, [shortest, longest] = KEY_LENGTH;
  // As in host.py: printable ASCII without spaces, the quote and the backslash.
  const wrong = [...value].some(char => char < "!" || char > "~" || char === "\u0022" || char === "\u005c");
  const good = !wrong && value.length >= shortest && value.length <= longest;
  show("keyHint", !value || good ? tr("От 16 знаков: латинские буквы, цифры и знаки") : wrong ? tr("Только латинские буквы, цифры и знаки, без пробелов, кавычек и обратной черты") :
    value.length > longest ? tr("Слишком длинный") : tr("Ещё знаков: ") + (shortest - value.length));
  $("keyHint").className = !value || good ? "" : "warn";
  $("keySave").disabled = !good || keyAsked;
}

/* The browser keeps sending the old password by itself. This address does not take it any more, so the
   browser turns to the new one and remembers it. The other requests may use the old one for some seconds. */
const keyEnter = password => new Promise(done => {
  const request = new XMLHttpRequest();
  request.open("GET", "/login", true, "admin", password);
  request.onload = () => done(request.status === 200);
  request.onerror = () => done(false);
  request.send();
});

$("keyValue").oninput = () => {
  keyNote("");
  keyCheck();
};
$("keyNew").onclick = () => {
  $("keyValue").value = newPassword();
  keyNote(tr("Сохраните его до того, как нажать «Сменить пароль»"), false);
  keyCheck();
  $("keyValue").select();
};
$("keyForm").onsubmit = async ev => {
  ev.preventDefault();
  if ($("keySave").disabled) return;
  const password = $("keyValue").value;
  if (!confirm(tr("Сменить пароль панели? Убедитесь, что сохранили новый. Все, кто знает старый, потеряют доступ."))) return;
  keyAsked = true;
  keyNote(tr("Загрузка…"), false);
  keyCheck();
  const answer = await askService("host", {password}, newPassword());
  const entered = answer && !answer.error && await keyEnter(password);
  keyAsked = false;
  if (answer && !answer.error) $("keyValue").value = "";
  keyNote(!answer ? tr("Служба управления не ответила") : answer.error ? tr("Не получилось: ") + answer.error :
    entered ? tr("Пароль изменён. При следующем входе введите новый.") : tr("Пароль изменён. Браузер сейчас спросит новый."), !answer || !!answer.error);
  keyCheck();
  refresh();
};
upkeepView.addEventListener("close", () => {
  $("keyValue").value = "";
  keyNote("");
  keyCheck();
});
keyCheck();

const hostState = data => { $("keyForm").hidden = !data.host; };
