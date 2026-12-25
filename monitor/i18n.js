"use strict";
/* The language of the page. The sources hold the Russian text, english.js translates it.
   Loaded before the page is parsed: the other scripts use LANG, LOCALE and tr(). */
const LANG = (() => {
  let choice = null;
  try { choice = JSON.parse(localStorage.getItem("language")); } catch { /* Storage is off. */ }
  return ["ru", "en"].includes(choice) ? choice : navigator.languages.some(l => /^ru\b/i.test(l)) ? "ru" : "en";
})();
const LOCALE = LANG === "ru" ? "ru-RU" : "en-GB";

// tr("text") or tr`text with ${values}`, whose places in the text are written as {}.
function tr(text, ...values) {
  const key = typeof text === "string" ? text : text.join("{}");
  const words = LANG === "ru" ? key : ENGLISH[key] ?? key;
  return values.length ? words.split("{}").reduce((all, part, i) => all + values[i - 1] + part) : words;
}

document.documentElement.lang = LANG;
// Hidden until translated, or the Russian text would flash.
if (LANG !== "ru") document.documentElement.classList.add("translating");

function translatePage() {
  const kept = el => el.closest("[translate=no], script, style");
  const translate = text => text.replace(/\S[^]*\S|\S/, words => tr(words.replace(/\s+/g, " ")));
  const walker = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode;
    if (text.data.trim() && !kept(text.parentElement)) text.data = translate(text.data);
  }
  for (const name of ["title", "aria-label", "placeholder"])
    for (const el of document.querySelectorAll(`[${name}]`)) if (!kept(el)) el.setAttribute(name, translate(el.getAttribute(name)));
  document.documentElement.classList.remove("translating");
}

// "interactive" comes after parsing and before the deferred scripts.
document.addEventListener("readystatechange", () => {
  if (document.readyState !== "interactive") return;
  if (LANG !== "ru") translatePage();
  for (const button of document.getElementById("language").children) {
    button.setAttribute("aria-pressed", String(button.value === LANG));
    button.onclick = () => {
      if (button.value === LANG) return;
      save("language", button.value);
      location.reload();
    };
  }
});
