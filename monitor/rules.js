"use strict";
/* Two tabs of the form with the settings of a server: the rules from its autoexec.cfg and the
   plugins. An empty field is "as in the mode". Used by edit.js. */
const RULES = [
  [tr("Начало матча"), [
    ["ready", tr("Готовы к старту, % игроков"), tr("Столько должны нажать готовность"), 1, 100],
    ["warmup", tr("Ждать после смены карты, с"), tr("Чтобы все успели загрузиться"), 0, 120],
    ["force", tr("Старт без остальных, с"), tr("После первого готового, 0 — ждать всех"), 0, 600],
    ["idle", tr("Отключать неактивных, с"), tr("0 — не отключать, иначе от 30"), 0, 3600],
    ["alltalk", tr("Голос слышат все"), tr("Иначе в матче только своя команда")]]],
  [tr("Сервер"), [
    ["reserved", tr("Резервных мест"), tr("Для тех, кто знает пароль резервного места"), 0, 16],
    ["weapon", tr("Оружие появляется через, с"), tr("Нужен плагин weaponspawnfixer"), 1, 60],
    ["timers", tr("Таймеры предметов"), tr("Показывают, когда появится броня и здоровье")]]],
  [tr("Голосования"), [
    ["vote", tr("Голосования"), ""],
    ["specvote", tr("Голосуют и зрители"), ""],
    ["midvote", tr("Голосовать во время матча"), ""],
    ["votelimit", tr("Голосований на игрока за карту"), tr("0 — без ограничения"), 0, 20],
    ["pass", tr("Проголосовать должны, % игроков"), tr("Тогда решает большинство"), 1, 100],
    ["rest", tr("Не повторять карту, матчей"), tr("0 — без ограничения, нужен плагин map_cooldown"), 0, 50]]]];
// The bits of g_voteFlags switch a callvote off. The rest of them stay as they are.
const VOTES = [[1, tr("Сменить карту")], [8, tr("Сменить режим")], [2, tr("Начать карту заново")], [4, tr("Следующая карта")],
  [2048, tr("Выбор карты после матча")], [16, tr("Выгнать игрока")], [128, tr("Перемешать команды")], [256, tr("Размер команд")]];
const NEEDED = ["monitoring", "permission", "plugin_manager"];
const PLUGINS = {
  balance:tr("Рейтинг игроков с qlstats и равные команды"),
  ban:tr("Баны из игры, !ban"),
  branding:tr("Надписи при загрузке карты"),
  changemap:tr("Возвращает первую карту, когда все ушли"),
  commands:tr("Список команд, !lc"),
  docs:tr("Описание команд файлом, !gencmd"),
  essentials:tr("Основные команды и подсчёт голосований"),
  listmaps:tr("Поиск карт, !listmaps"),
  log:tr("Журнал чата и команд"),
  map_cooldown:tr("Не даёт голосовать за недавние карты"),
  mapvote_guard:tr("Защита от падения при голосовании сразу после смены карты"),
  monitoring:tr("Данные для этой панели"),
  motd:tr("Сообщение при входе, !setmotd"),
  permission:tr("Права игроков, !setperm"),
  plugin_manager:tr("Загрузка плагинов из игры, !load"),
  pummel:tr("Счёт убийств перчаткой"),
  silence:tr("Запрет чата, !silence"),
  sv_fps:tr("Частота сервера, !svfps"),
  uberstats:tr("Рекорды и награды после матча"),
  weaponspawnfixer:tr("Держит заданное время появления оружия"),
  welcome_stats:tr("Приветствие со статистикой игрока"),
  workshop:tr("Загрузка предметов Workshop игрокам"),
};
const yesNo = value => value ? tr("да") : tr("нет");
const ruleInput = key => $("rule-" + key);
// What the service told: {rules: {key: [own, of the mode]}, plugins: {own, default, all}}, and the choice.
let ruled = null, ruleVotes = 0, rulePlugins = new Set();

const pluginsChosen = () => ruled.plugins.own ?? ruled.plugins.default;

function ruleField([key, title, hint, low, high]) {
  const label = node("label", ""), [own, common] = ruled.rules[key];
  const input = document.createElement(high == null ? "select" : "input");
  input.id = "rule-" + key;
  if (high == null) input.replaceChildren(new Option(tr("Как в режиме: ") + yesNo(common), ""), new Option(tr("Да"), "1"), new Option(tr("Нет"), "0"));
  else Object.assign(input, {inputMode:"numeric", maxLength:4, placeholder:tr("как в режиме: ") + common});
  input.value = own ?? "";
  label.append(node("span", title), input, node("small", hint));
  return label;
}

function rulesFill(data) {
  ruled = data;
  // An older service tells nothing about them.
  for (const button of $("editTabs").children) if (["rules", "plugins"].includes(button.value)) button.hidden = !data.rules;
  if (!data.rules) return;
  $("ruleGroups").replaceChildren(...RULES.flatMap(([title, fields]) => {
    const known = fields.filter(([key]) => data.rules[key]), box = node("div", "", "fields");
    box.append(...known.map(ruleField));
    return known.length ? [node("h3", title), box] : [];
  }));
  ruleVotes = data.rules.votes[0] ?? data.rules.votes[1];
  $("ruleVotes").replaceChildren(...VOTES.map(([bit, title]) => {
    const label = node("label", ""), box = document.createElement("input");
    box.type = "checkbox";
    box.value = bit;
    box.checked = !(ruleVotes & bit);
    label.append(box, title);
    return label;
  }));
  rulePlugins = new Set(pluginsChosen());
  pluginRows();
}

function pluginRows() {
  $("pluginRows").replaceChildren(...[...new Set([...ruled.plugins.all, ...rulePlugins])].sort().map(name => {
    const label = node("label", ""), box = document.createElement("input"), about = node("span", "");
    box.type = "checkbox";
    box.value = name;
    box.checked = rulePlugins.has(name);
    // The panel does not work without them, but one that is off can be turned on.
    box.disabled = box.checked && NEEDED.includes(name);
    about.append(node("b", name), node("small", ruled.plugins.all.includes(name) ? PLUGINS[name] ?? tr("Добавлен на хосте") : tr("Файла нет на хосте")));
    label.append(box, about);
    return label;
  }));
}

// The changes for the request, or null while something is wrong.
function rulesCheck() {
  if (!ruled.rules) return {};
  const mistake = {}, rules = {}, keys = [];
  for (const [key, , , low, high] of RULES.flatMap(([, fields]) => fields)) {
    if (!ruled.rules[key]) continue;
    const typed = ruleInput(key).value.trim(), value = typed === "" ? null : +typed;
    keys.push(key);
    if (high != null && typed && (!/^\d+$/.test(typed) || value < low || value > high || key === "idle" && value && value < 30))
      mistake[key] = key === "idle" ? tr`0 или от 30 до ${high}` : tr`От ${low} до ${high}`;
    else if (value !== ruled.rules[key][0]) rules[key] = value;
  }
  showMistakes(ruleInput, keys, mistake);
  const [own, common] = ruled.rules.votes, wrong = Object.keys(mistake).length > 0;
  if (ruleVotes !== (own ?? common)) rules.votes = ruleVotes === common ? null : ruleVotes;
  const same = sameMaps(rulePlugins, new Set(ruled.plugins.default)), needed = NEEDED.filter(name => ruled.plugins.all.includes(name) && !rulePlugins.has(name));
  show("editRulesTab", tr("Правила") + (wrong ? " ⚠" : ""));
  show("editPluginsTab", tr("Плагины") + " · " + rulePlugins.size + (needed.length ? " ⚠" : ""));
  show("pluginNote", needed.length ? tr("Панели нужны плагины: ") + needed.join(", ") : same ? tr("Плагины как в режиме, список обновляется вместе с проектом") : tr("Свой список этого сервера"));
  $("pluginNote").className = needed.length ? "warn" : "";
  $("pluginDefault").disabled = same;
  if (wrong || needed.length) return null;
  return {...(Object.keys(rules).length ? {rules} : {}),
    ...(sameMaps(rulePlugins, new Set(pluginsChosen())) ? {} : {plugins:same ? null : [...rulePlugins].sort()})};
}

$("ruleVotes").onchange = ev => { ruleVotes = ev.target.checked ? ruleVotes & ~ev.target.value : ruleVotes | ev.target.value; };
$("pluginRows").onchange = ev => rulePlugins[ev.target.checked ? "add" : "delete"](ev.target.value);
$("pluginDefault").onclick = () => {
  rulePlugins = new Set(ruled.plugins.default);
  pluginRows();
  editCheck();
};
