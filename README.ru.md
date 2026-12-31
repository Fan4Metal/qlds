# Выделенный сервер Quake Live

[English](README.md) · **Русский**

Выделенные серверы [Quake Live](https://store.steampowered.com/app/282440/Quake_Live/)
в Docker с плагинами [minqlx](https://github.com/MinoMino/minqlx) и хранилищем
Redis. Работают на собственном образе репозитория `ghcr.io/fan4metal/qlds`
(см. [Образ сервера](#образ-сервера)), конфиги взяты из
[Quake Live Server Standards](https://github.com/quakelive-server-standards/quakelive-server-standards).
Предусмотрено несколько серверов с общими Redis и volume'ом Steam Workshop:

| Сервер | Режим | Конфиг | Профиль |
|--------|-------|--------|---------|
| `ffa` | Classic Free-For-All | [servers/ffa/](servers/ffa/) | `ffa` (или `ffa_all`, `all`) |
| `instagib_ffa_pql` | PQL Instagib FFA (кастомная фабрика) | [servers/instagib_ffa_pql/](servers/instagib_ffa_pql/) | `instagib` (или `ffa_all`, `all`) |
| `duel` | Duel (сток, без модификаций геймплея) | [servers/duel/](servers/duel/) | `duel` (или `all`) |
| `tdm` | Team Deathmatch (сток, без модификаций геймплея) | [servers/tdm/](servers/tdm/) | `tdm` (или `all`) |
| `ctf` | Capture the Flag (сток, без модификаций геймплея) | [servers/ctf/](servers/ctf/) | `ctf` (или `all`) |
| `ca` | Clan Arena (сток, без модификаций геймплея) | [servers/ca/](servers/ca/) | `ca` (или `all`) |

Все серверы описаны в [compose.yml](compose.yml) и закрыты профилями Compose:
`ffa`, `instagib`, `duel`, `tdm`, `ctf`, `ca` (по одному серверу), `ffa_all` (оба FFA-сервера) либо
`all` (все сразу). Какие из них стартуют по умолчанию, задаётся через
`COMPOSE_PROFILES` в `.env` — в шаблоне `ffa` (см.
[Запуск серверов](#запуск-серверов)).

## Содержание

- [Установка одной командой](#установка-одной-командой)
- [Требования](#требования)
- [Быстрый старт](#быстрый-старт)
  - [Запуск серверов](#запуск-серверов)
- [Структура конфигурации](#структура-конфигурации)
- [Секреты и личные данные](#секреты-и-личные-данные)
- [Серверы из панели](#серверы-из-панели)
- [Порты](#порты)
- [Гео-блокировка (фаервол хоста)](#гео-блокировка-фаервол-хоста)
- [Карты и Steam Workshop](#карты-и-steam-workshop)
  - [Как работает загрузка](#как-работает-загрузка)
- [Администрирование](#администрирование)
  - [Связь со Steam](#связь-со-steam)
- [Статистика и ELO (qlstats.net)](#статистика-и-elo-qlstatsnet)
- [Данные и персистентность](#данные-и-персистентность)
  - [Бэкап и восстановление базы Redis](#бэкап-и-восстановление-базы-redis)
  - [Логи падений](#логи-падений)
- [Образ сервера](#образ-сервера)
  - [Как устроена публикация](#как-устроена-публикация)
  - [Выпуск нового образа](#выпуск-нового-образа)
  - [Обновление серверов](#обновление-серверов)
  - [Локальная сборка](#локальная-сборка)
- [Мониторинг (по желанию)](#мониторинг-по-желанию)
- [Лицензия / благодарности](#лицензия--благодарности)

## Установка одной командой

Для чистого VPS с Ubuntu 24.04 или Debian 13, x86_64, от 1 ГБ памяти и 5 ГБ
свободного места:

```bash
curl -fsSL https://raw.githubusercontent.com/Fan4Metal/qlds/master/install.sh -o install.sh
sudo bash install.sh
```

Скрипт спросит ваш SteamID64, нужны ли фильтр и геоблок, и установит:

- Docker, если его нет;
- проект в `/opt/qlds`, образы и карты;
- [панель](monitor/README.md) и службу управления серверами;
- [фильтр XDP](https://github.com/Fan4Metal/xdp-rate-limit-smart) от флуда. Если с ним
  пропадёт связь, он сам отключится.

В конце он напечатает команду SSH-туннеля, адрес панели и пароль. Серверы создаются
уже там, кнопкой «Создать сервер».

| Команда | Что делает |
|---------|------------|
| `sudo bash /opt/qlds/install.sh --info` | Ещё раз покажет, как открыть панель |
| `sudo bash /opt/qlds/install.sh --update` | Ставит новую версию. Работающие игры не трогает. Для всего, кроме фильтра, есть кнопка в панели |
| `sudo bash /opt/qlds/install.sh --add-filter` | Ставит фильтр XDP, если при установке от него отказались. То же делает кнопка в панели |
| `sudo bash /opt/qlds/install.sh --uninstall` | Удаляет всё, о данных спрашивает отдельно |

- Повторный запуск продолжает с места остановки и не перезаписывает настройки и пароли.
- Без вопросов: `sudo bash install.sh --yes --owner 7656119XXXXXXXXXX`, при желании
  с `--no-filter` или `--geoblock`. Журнал — `/var/log/qlds-install.log`.
- Debian 12 и более новые Ubuntu тоже должны подойти, но на них скрипт ещё не проверяли.
- В Ubuntu 22.04 панель работает, а фильтр нет: там слишком старая libbpf.
- Контейнеры (OpenVZ, LXC) не подойдут, нужна виртуальная машина (KVM).
- Ваш адрес при установке попадает в белый список фильтра.

Дальше на этой странице — установка вручную и все настройки.

## Требования

- [Docker](https://docs.docker.com/get-docker/) и плагин Docker Compose 2.20 или новее
- Открытые порты на хосте/фаерволе (см. [Порты](#порты))

## Быстрый старт

```bash
# 1. Скопировать секреты и список доступа (все файлы в .gitignore)
cp servers/ffa/secret.cfg.example servers/ffa/secret.cfg
cp servers/instagib_ffa_pql/secret.cfg.example servers/instagib_ffa_pql/secret.cfg
cp servers/duel/secret.cfg.example servers/duel/secret.cfg
cp servers/tdm/secret.cfg.example servers/tdm/secret.cfg
cp servers/ctf/secret.cfg.example servers/ctf/secret.cfg
cp servers/ca/secret.cfg.example servers/ca/secret.cfg
cp access.txt.example access.txt
cp .env.example .env

# 2. Отредактировать файлы secret.cfg -> пароли, SteamID64 (qlx_owner), имя сервера
# 3. Отредактировать access.txt        -> SteamID64 как admin

# 4. Запустить (поднимет только FFA; остальные серверы — см. «Запуск серверов»)
docker compose up -d

# Логи / наблюдение за запуском
docker compose logs -f ffa      # Docker хранит последние 30 МБ на сервер
```

Остановка — `docker compose down` (данные Redis сохраняются в volume `redis`).

### Запуск серверов

У каждого игрового сервера свой **профиль** Compose — `ffa`, `instagib`, `duel`,
`tdm`, `ctf` и `ca`.
Два FFA-сервера дополнительно входят в `ffa_all`, а все — в `all`. (`redis` и
init-сервис `workshop` профиля не имеют и поднимаются всегда.) Выбор того, что
запускать:

```bash
docker compose --profile ffa up -d          # только FFA
docker compose --profile instagib up -d     # только инстагиб
docker compose --profile duel up -d         # только duel
docker compose --profile tdm up -d          # только TDM
docker compose --profile ctf up -d          # только CTF
docker compose --profile ca up -d           # только CA
docker compose --profile ffa_all up -d      # оба FFA-сервера (ffa + instagib)
docker compose --profile all up -d          # все серверы
```

Что поднимает обычный `docker compose up -d` (без `--profile`), задаётся через
`COMPOSE_PROFILES` в `.env` — в шаблоне `ffa`. Значение меняется, чтобы
стартовало другое:

```dotenv
# .env
COMPOSE_PROFILES=all        # все серверы; либо `duel`, либо `ffa,duel` и т.д.
```

CLI-флаг `--profile` перекрывает значение из `.env`. Важно: запуск другого набора
профилей **не останавливает** серверы, уже поднятые из предыдущего набора, — их
нужно гасить явно, например `docker compose --profile all down` или
`docker compose stop duel`.

Остановленный вручную сервер не запустится и после перезагрузки хоста. Но следующий
`docker compose up -d` поднимет его снова, если его профиль указан в
`COMPOSE_PROFILES`. Чтобы отключить сервер насовсем, уберите оттуда профиль и
выполните `docker compose rm -sf duel`. Настройки в `servers/` останутся.

## Структура конфигурации

Конфиг каждого сервера лежит в своём каталоге ([servers/ffa/](servers/ffa/),
[servers/instagib_ffa_pql/](servers/instagib_ffa_pql/), [servers/duel/](servers/duel/), [servers/tdm/](servers/tdm/),
[servers/ctf/](servers/ctf/), [servers/ca/](servers/ca/)) с одинаковой структурой
файлов; каталог [minqlx-plugins/](minqlx-plugins/), [workshop.txt](workshop.txt)
и `access.txt` — общие. В таблице ниже — FFA-сервер; остальные устроены так же.

| Файл | Назначение |
|------|-----------|
| [compose.yml](compose.yml) | Все сервисы-серверы (каждый под своим профилем Compose), общие `workshop`/`redis`, volume'ы |
| `.env` | Настройки этого хоста (не в git, шаблон [.env.example](.env.example)). Профили Compose по умолчанию — какие серверы поднимает обычный `docker compose up` |
| [servers/ffa/server.cfg](servers/ffa/server.cfg) | Базовый конфиг QLDS (Redis, floodprotect, master) |
| [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg) | Геймплей: ротация карт, голосования, warmup, брендинг, minqlx |
| `servers/ffa/secret.cfg` | **Секреты и личные данные** (не в git) — пароли, `qlx_owner`, имя сервера, брендинг |
| [servers/ffa/secret.cfg.example](servers/ffa/secret.cfg.example) | Шаблон для `secret.cfg` |
| [servers/ffa/mappool.txt](servers/ffa/mappool.txt) | Пул карт ротации |
| [workshop.txt](workshop.txt) | ID предметов Steam Workshop для загрузки, **общий для всех серверов** |
| [minqlx-plugins/](minqlx-plugins/) | Python-плагины minqlx, **общие для всех серверов** (duel, TDM, CTF и CA пропускают `weaponspawnfixer`, `uberstats`, `pummel`) |
| `access.txt` | Список admin / mod / ban (не в git; сервер правит его в рантайме), общий для всех серверов |
| [access.txt.example](access.txt.example) | Шаблон для `access.txt` |
| [Dockerfile](Dockerfile) | Образ, на котором работают все игровые серверы (см. [Образ сервера](#образ-сервера)) |
| [geoblock/geoblock.conf](geoblock/geoblock.conf) | Разрешённые страны и защищаемые порты фаервола хоста (см. [Гео-блокировка](#гео-блокировка-фаервол-хоста)) |
| `geoblock/panel.conf` | Страны, выбранные в панели, сильнее `geoblock.conf` (в git не попадает, пишет служба управления) |
| `geoblock/allow.txt` | Адреса, которые фаервол пропускает всегда (в git не попадает; шаблон [geoblock/allow.txt.example](geoblock/allow.txt.example)) |

У инстагиб-сервера есть один файл, которого нет у FFA, — кастомная игровая
фабрика [servers/instagib_ffa_pql/instagib_ffa_pql.factories](servers/instagib_ffa_pql/instagib_ffa_pql.factories)
(правила PQL Instagib). Она монтируется в `baseq3/scripts/`, откуда Quake Live
грузит `*.factories`. Серверам duel, TDM, CTF и CA такой файл не нужен — они используют
**стоковые фабрики `duel`, `tdm`, `ctf` и `ca`** без геймплейных cvar'ов, поэтому играются как
ванильные. По той же причине у них фиксированный список плагинов:
`qlx_plugins` в [servers/duel/autoexec.cfg](servers/duel/autoexec.cfg),
[servers/tdm/autoexec.cfg](servers/tdm/autoexec.cfg), [servers/ctf/autoexec.cfg](servers/ctf/autoexec.cfg) и
[servers/ca/autoexec.cfg](servers/ca/autoexec.cfg) загружает все общие плагины, *кроме* трёх,
неуместных в стоковом режиме: `weaponspawnfixer` (принудительно выставляет время
респавна оружия по `g_weaponrespawn`, заданному значением `1` только на
FFA-серверах, и перекрыл бы то, что определяет стоковая фабрика), `uberstats`
(надписи о сериях по центру экрана и рассчитанные на FFA награды в конце матча)
и `pummel` (дублирует звук humiliation и сообщение в чат, о которых игра сообщает
сама). Плагин, добавленный позже в [minqlx-plugins/](minqlx-plugins/), требуется
дописать и в эти списки, иначе эти серверы его не загрузят. Тот же список стоит в
`QLX_PLUGINS` в [compose.yml](compose.yml): действует именно он, конфиг для этого
читается слишком поздно. Из панели список меняется на вкладке «Плагины» в настройках сервера.
У каждого сервера своя логическая база Redis (`qlx_redisDatabase` = `0` для FFA,
`1` для инстагиба, `2` для duel, `3` для TDM, `4` для CTF, `5` для CA), поэтому баны и статистика
изолированы.

`autoexec.cfg` выполняется при старте и **последним шагом** запускает `secret.cfg`,
поэтому значения оттуда перекрывают всё заданное ранее. Так все секреты и личные
идентификаторы каждого сервера лежат в одном неотслеживаемом файле.

## Секреты и личные данные

В репозиторий не попадает ничего чувствительного. Всё приватное лежит в
git-ignored файлах, создаваемых из шаблонов `*.example`:

**`servers/ffa/secret.cfg`**, **`servers/instagib_ffa_pql/secret.cfg`**, **`servers/duel/secret.cfg`**, **`servers/tdm/secret.cfg`**, **`servers/ctf/secret.cfg`** и **`servers/ca/secret.cfg`** (по одному на сервер)
- `zmq_rcon_password` / `zmq_stats_password` — пароли API rcon и статистики
- `sv_privatePassword` — пароль зарезервированных слотов
- `qlx_owner` — SteamID64 владельца (без него minqlx не выполняет админ-команды)
- `sv_hostname`, `qlx_serverBrandTopField`, `qlx_serverBrandBottomField` — имя и брендинг сервера
- `sv_tags` (опционально, по умолчанию закомментировано) — доп. теги в браузере серверов

Каждому серверу стоит задать свой `sv_hostname`, чтобы они различались в браузере
серверов.

**`access.txt`** (общий для всех серверов)
- SteamID64 владельца с пометкой `admin`

SteamID64 можно узнать на [steamid.io](https://steamid.io/).

## Серверы из панели

[Панель мониторинга](monitor/README.md#управление-серверами) умеет создавать серверы сама,
сколько угодно одного режима. Каждый такой сервер — папка `instances/<режим>-<порт>`,
в git она не попадает. Режим, карты и плагины общие с `servers/<режим>`, поэтому
обновления проекта доходят и до них.

Любому серверу, и из `compose.yml` тоже, панель может дать свой список карт и свои карты
из Steam Workshop. Они лежат в `instances/<сервер>/`, файлы проекта не меняются.

Служба управления описывает всё это в `instances/compose.json`. Чтобы это видела и команда
`docker compose`, один раз добавьте файл и профиль в `.env`:

```dotenv
COMPOSE_FILE=compose.yml:instances/compose.json
COMPOSE_PROFILES=ffa,instances
```

Без этого панель работает как обычно, но `docker compose up -d` не обновит образ таких
серверов, `docker compose down` их не остановит, а серверу со своим списком карт
`docker compose up -d` вернёт список проекта.

## Порты

| Сервер | Порт | Протокол | Назначение |
|--------|------|----------|------------|
| `ffa` | 27960 | UDP | Игровой трафик |
| `ffa` | 27960 | TCP | Статистика ZMQ |
| `ffa` | 28960 | TCP | Rcon ZMQ |
| `instagib_ffa_pql` | 27961 | UDP | Игровой трафик |
| `instagib_ffa_pql` | 27961 | TCP | Статистика ZMQ |
| `instagib_ffa_pql` | 28961 | TCP | Rcon ZMQ |
| `duel` | 27962 | UDP | Игровой трафик |
| `duel` | 27962 | TCP | Статистика ZMQ |
| `duel` | 28962 | TCP | Rcon ZMQ |
| `tdm` | 27963 | UDP | Игровой трафик |
| `tdm` | 27963 | TCP | Статистика ZMQ |
| `tdm` | 28963 | TCP | Rcon ZMQ |
| `ctf` | 27964 | UDP | Игровой трафик |
| `ctf` | 27964 | TCP | Статистика ZMQ |
| `ctf` | 28964 | TCP | Rcon ZMQ |
| `ca` | 27965 | UDP | Игровой трафик |
| `ca` | 27965 | TCP | Статистика ZMQ |
| `ca` | 28965 | TCP | Rcon ZMQ |

Маппинг портов настраивается в [compose.yml](compose.yml) — если нужны другие
внешние порты.

## Гео-блокировка (фаервол хоста)

[geoblock/geoblock.sh](geoblock/geoblock.sh) отбрасывает трафик на порты серверов
(игра, статистика и rcon: `27960-27975`, `28960-28975`, UDP и TCP) со всех
адресов вне разрешённых стран — по умолчанию Европа вместе с Россией. Работает
на Linux-хосте (VPS), не в контейнере; нужны `ipset`, `iptables` и `curl`
(`apt install ipset iptables curl`).

Проще всего управлять им из [панели мониторинга](monitor/README.md): вкладка «География»,
кнопка «Настроить». Там геоблок включается и выключается, выбираются открытые страны и
исключения, а недостающие пакеты ставятся сами. То же вручную:

```bash
sudo bash geoblock/geoblock.sh install   # правила сейчас, при каждой загрузке / старте Docker, списки раз в неделю
sudo bash geoblock/geoblock.sh apply     # применить правку geoblock.conf или allow.txt (докачать только новые страны)
sudo bash geoblock/geoblock.sh status    # загруженные сети, правила со счётчиками отброшенного, таймер
sudo bash geoblock/geoblock.sh update    # скачать свежие списки и сразу применить
sudo bash geoblock/geoblock.sh uninstall # убрать всё
```

- **Почему не ufw / INPUT:** Docker публикует порты через DNAT, их трафик идёт
  через `FORWARD` и до ufw не доходит. Правила стоят в цепочке Docker
  `DOCKER-USER` (а для IPv6, который доходит до контейнеров через
  `docker-proxy`, — ещё и в `INPUT`).
- **Страны, порты, всегда разрешённые хосты:** [geoblock/geoblock.conf](geoblock/geoblock.conf).
  Списки стран берутся с [ipdeny.com](https://www.ipdeny.com/), а если он недоступен,
  то из [ipverse](https://github.com/ipverse/country-ip-blocks), и кэшируются в
  `/var/lib/qlds-geoblock`, так что после перезагрузки сеть не нужна.
- **Сменить страны:** `GEOBLOCK_COUNTRIES` — список *разрешённых* стран
  (двухбуквенные коды ISO 3166 строчными, через пробел): добавьте код, чтобы
  пустить страну, удалите — чтобы закрыть. Затем на каждом сервере с geoblock
  `git pull` и `sudo bash geoblock/geoblock.sh apply`: он докачает списки только
  новых стран, а удалённые сразу выпадут из правил.
- **Выбор, сделанный в панели,** хранится в `geoblock/panel.conf` (в git не попадает) и
  сильнее, чем `GEOBLOCK_COUNTRIES` здесь. Чтобы вернуться к `geoblock.conf`, удалите этот
  файл и примените заново.
- **Исключения:** скопируйте [geoblock/allow.txt.example](geoblock/allow.txt.example)
  в `geoblock/allow.txt` (в git не попадает) и впишите IP/сети, которые надо
  пропускать, например свой адрес в поездке, затем
  `sudo bash geoblock/geoblock.sh apply`. Частные сети (LAN, Tailscale) и
  `qlstats.net` разрешены всегда.
- Проверяются только подключения **к** этим портам: исходящий трафик серверов в
  Steam, Workshop и qlstats не затрагивается.
- **Браузеры серверов:** у Steam один мастер-лист на весь мир, серверы остаются
  в нём зарегистрированы — скрыть их по регионам там нельзя. Но от мастера
  браузер получает только адреса, а название, карту, игроков и пинг запрашивает
  у каждого сервера напрямую — на тот самый игровой порт, который закрыт. Поэтому
  вне разрешённых стран серверы не отвечают: браузеры там их не показывают или
  показывают недоступными, без подробностей.
- **Сайты со списками серверов** ведут себя так же — в зависимости от того,
  откуда их опросчик. [ql.syncore.org](https://ql.syncore.org/) опрашивает не из
  Европы, и серверы оттуда пропадают; чтобы они там остались, добавьте адрес его
  опросчика в `geoblock/allow.txt`. Списки, опрашивающие из Европы, показывают
  серверы как прежде.
- Неудачная загрузка или ошибочная запись не оставляют недособранный список:
  остаются прежние правила.
- После смены маппинга портов в [compose.yml](compose.yml) поправьте
  `GEOBLOCK_PORTS` и примените заново.

## Карты и Steam Workshop

- Пул ротации — [servers/ffa/mappool.txt](servers/ffa/mappool.txt) (по строке `карта|фабрика`).
- Плагин [map_cooldown](minqlx-plugins/map_cooldown.py) может запрещать
  голосование (`callvote map`) за доигранную карту на несколько следующих матчей,
  но не дольше 8 часов. По умолчанию он выключен (`0`): число матчей задаёт
  `qlx_mapCooldownMatches` в [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg).
  Список таких карт показывает `!recent`.
- Кастомные карты берутся из Steam Workshop; их ID перечислены в
  [workshop.txt](workshop.txt).

### Как работает загрузка

У сервера Quake Live есть **встроенный** загрузчик, который качает айтемы из
`workshop.txt` при старте, но в контейнерах он крайне ненадёжен — часто виснет
на `Waiting on Workshop downloads: 0.00%` или падает с
`Download item … failed with EResult code 2`.

Чтобы этого избежать, отдельный одноразовый **init-сервис `workshop`**
(см. [compose.yml](compose.yml)) использует `steamcmd` — надёжный штатный
загрузчик Steam — и скачивает все ID из `workshop.txt` в общий Docker-volume
`steamapps` **до** старта игрового сервера. Логика загрузки —
[scripts/download-workshop.sh](scripts/download-workshop.sh). Сервер QL затем
монтирует этот volume read-only; манифест, записанный steamcmd, помечает айтемы
как установленные, поэтому сервер не запускает свою (сломанную) загрузку.

- **Первый** `docker compose up` дольше — steamcmd качает контент; последующие
  запуски быстрые, т.к. steamcmd пропускает уже скачанное.
- Чтобы добавить карту: вписать её Workshop ID в `workshop.txt`, добавить карту
  в `mappool.txt` и перезапустить стек.
- Принудительно перекачать: `docker compose down`, затем
  `docker volume rm qlds_steamapps`.
- Бинарников Workshop в репозитории нет.

## Администрирование

Команды minqlx вводятся в игре (префикс по умолчанию `!`). Несколько частых:

- `!help` — список команд
- `!map <карта> <фабрика>` — смена карты (например, `!map campgrounds ffa`)
- `!ban <id>` / `!kick <id>` — модерация
- `!setperm <id> <уровень>` — уровень прав игрока, от 0 до 5
- `!reload_access` — перечитать `access.txt` после ручной правки

То же самое делает кнопка «Права и баны» на вкладке «Игроки» панели
мониторинга: уровни и баны minqlx на выбранных серверах и роли в `access.txt`.
Файл подключён только для чтения и общий для всех серверов. Игра перечитывает
его при каждой смене карты.

### Связь со Steam

Сервер виден в браузерах серверов, только пока он залогинен в Steam. Если он
пропал из списка, хотя на запросы отвечает, ищите
`Failed to connect to Steam servers` в `docker compose logs`, а адрес, в который
он раз за разом стучится, — в `/home/steam/Steam/logs/connection_log_<порт>.txt`
внутри контейнера.

В образе нет состояния Steam-клиента, поэтому при каждом запуске клиент сервера
берёт у Steam актуальный список серверов подключения (CM). В прежнем образе
`quakeliveserverstandards/ql-server` лежал закэшированный список CM от 2022 года;
когда в декабре 2026 года первый адрес в нём, `155.133.250.139`, перестал
отвечать, клиент пробовал только его и больше не залогинивался.

## Статистика и ELO (qlstats.net)

[qlstats.net](https://qlstats.net) собирает статистику игроков и даёт ELO по
режимам, который плагин `balance` использует для `!elo` и балансировки. Конфиг уже
настроен на него (`qlx_balanceUrl "qlstats.net"`, `qlx_balanceUseLocal "0"`), но
сервер нужно **зарегистрировать**, чтобы фидер qlstats подключился к нему и начал
собирать статистику.

Предпосылки (в репозитории уже выставлены):

- `zmq_stats_enable "1"` и `zmq_stats_password` (в `servers/ffa/secret.cfg`).
- Порт ZMQ-статистики доступен из интернета. Здесь статистика идёт по **TCP
  27960** (тот же номер, что и игровой порт), и [compose.yml](compose.yml) его
  уже публикует — на файрволе хоста порт тоже должен быть открыт.

Регистрация:

1. На <https://qlstats.net> нажать кнопку **Add server** (откроется панель
   регистрации сервера; собственный адрес панели со временем может меняться).
2. Указать `<ip-сервера>:27960` и `zmq_stats_password` из `servers/ffa/secret.cfg`.
3. Отправить форму. Фидер подключится к сокету статистики; ELO появится через
   несколько сыгранных матчей.

Для повторной проверки после изменения настроек — на той же странице кликнуть по
порту (подставит `server:port`), ввести только текущий ZMQ Stats Password и снова
отправить. Ошибка `can't connect` обычно означает, что `zmq_stats_enable` не
`1`, порт закрыт, либо пароль / ip / порт не совпадают.

Каждый сервер регистрируется отдельно, со своим `zmq_stats_password`:
инстагиб-сервер использует **TCP 27961** (`servers/instagib_ffa_pql/secret.cfg`), duel —
**TCP 27962** (`servers/duel/secret.cfg`), TDM — **TCP 27963** (`servers/tdm/secret.cfg`),
CTF — **TCP 27964** (`servers/ctf/secret.cfg`), CA — **TCP 27965** (`servers/ca/secret.cfg`).

## Данные и персистентность

Состояние хранится в двух именованных Docker-volume'ах:

- `redis` — база minqlx (права, баны, статистика)
- `steamapps` — скачанный контент Steam Workshop

Чтобы очистить:

```bash
docker compose down
docker volume rm qlds_redis qlds_steamapps   # имена могут быть с префиксом папки проекта
```

### Бэкап и восстановление базы Redis

```bash
bash scripts/backup-redis.sh            # создаёт backups/redis-<timestamp>.rdb
bash scripts/restore-redis.sh <файл>    # останавливает стек, восстанавливает, запускает
```

Бэкап сначала делает синхронный `SAVE`, чтобы снимок был актуальным;
восстановление кладёт файл прямо в volume `qlds_redis` при остановленном стеке
(создавая том при необходимости — работает и на новом сервере). Дампы
(`backups/`, `*.rdb`) в git не попадают.

С панелью мониторинга и её службой управления есть копия всего в одном файле: настройки и пароли
серверов, Redis, данные панели. Её делают и скачивают в панели или на хосте:

```bash
sudo python3 control/backup.py create          # создаёт backups/qlds-<timestamp>.tar.gz
sudo python3 control/backup.py restore <файл>  # останавливает серверы, восстанавливает, запускает панель
```

### Логи падений

Docker перезапускает упавший сервер, но его лог пропадает, когда контейнер создаётся
заново, например при обновлении. Служба
[управления серверами](monitor/README.md#управление-серверами) сохраняет последние
5000 строк в `crashes/<время UTC>-<сервер>.log`, обычно в конце есть трассировка стека
движка. Панель для этого не нужна:

```bash
sudo python3 control/control.py install   # повторить и после обновления проекта
ls crashes/
```

Остановка и перезапуск вручную падением не считаются. Если сервер падает снова в
течение двух минут, остаётся только первый лог. Хранятся 50 последних файлов,
в панели их открывает кнопка «Журнал» на карточке сервера. Строки с
паролями вырезаются, но имена и адреса игроков остаются: просмотрите файл, прежде чем
кому-то его отправить. В git папка не попадает.

## Образ сервера

Все игровые серверы работают на `ghcr.io/fan4metal/qlds`. Его собирает из
[Dockerfile](Dockerfile) workflow [.github/workflows/image.yml](.github/workflows/image.yml)
и публикует в GitHub Container Registry. Тег образа задаётся в одном месте —
`x-ql-image` в начале [compose.yml](compose.yml).

- **Состав:** выделенный сервер Quake Live, minqlx (закреплённый коммит),
  стоковые плагины minqlx на случай, если каталог плагинов не смонтирован, и
  Python-зависимости плагинов из пакетов Debian 12. Ни steamcmd, ни компилятора,
  ни состояния Steam-клиента.
- **Размер:** около 2,3 ГБ на диске и 1,05 ГБ на скачивание против 3,7 ГБ и
  1,5 ГБ у заменённого образа `quakeliveserverstandards/ql-server`.
- **Раскладка:** как у того образа (пользователь `steam`, сервер в
  `/home/steam/ql`), те же переменные окружения (`NET_PORT`, `SV_HOSTNAME`,
  `QLX_PLUGINS`, …; см. [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg)).
- **Остановка:** по SIGTERM сервер не завершается, поэтому образ сразу
  останавливает его через SIGKILL; `docker compose stop` занимает меньше секунды.

### Как устроена публикация

[.github/workflows/image.yml](.github/workflows/image.yml) работает в GitHub
Actions; ни на своей машине, ни на серверах собирать ничего не нужно.

| Событие | Результат |
|---------|-----------|
| push тега `image-vX.Y.Z` | сборка и **публикация** в GHCR |
| pull request, меняющий `Dockerfile`, `.dockerignore` или сам workflow | только сборка, для проверки |
| любой другой push в master | ничего |

- **Теги:** `image-v1.2.3` публикует `1.2.3`, `1.2`, `1` и `latest`.
- **Доступ:** workflow логинится в `ghcr.io` встроенным `GITHUB_TOKEN`
  (`packages: write`); заводить секреты не нужно.
- **Видимость:** пакет привязан к этому публичному репозиторию (то же имя,
  метка `org.opencontainers.image.source`), поэтому он публичный: серверы
  скачивают его без `docker login`.
- **Без кэша сборки** намеренно: каждый выпуск скачивает актуальный QLDS и
  пакеты Debian, а не переиспользует старые слои. Сборка идёт 2–3 минуты.
- Прогоны: вкладка Actions репозитория или `gh run list --workflow=image.yml`.
  Опубликованные версии: <https://github.com/Fan4Metal/qlds/pkgs/container/qlds>.

### Выпуск нового образа

```bash
# 1. Изменить Dockerfile (пины версий — в начале каждой стадии), закоммитить, запушить.
#    Проверить заранее можно через pull request: workflow соберёт образ, не публикуя.
# 2. Поставить тег и запушить его; Actions соберёт и опубликует образ.
git tag -a image-v1.0.1 -m "Server image 1.0.1"
git push origin image-v1.0.1
gh run watch
# 3. Перевести на него серверы: прописать тег в x-ql-image в начале compose.yml,
#    закоммитить и запушить.
```

### Обновление серверов

[compose.yml](compose.yml) закреплён на точной версии, а не на `latest`, так что
серверы меняются, только когда меняется тег в `x-ql-image`. На каждом сервере:

```bash
cd ~/qlds
git pull                     # приносит новый тег в compose.yml
docker compose pull
docker compose up -d
docker image prune -f        # удалить предыдущий образ (важно на маленьких дисках)
```

**Один раз, если `.env` ещё хранится в Git** (его показывает `git ls-files .env`): теперь это
файл хоста, в репозитории остался только шаблон `.env.example`. Изменённый файл остановит
`git pull`, а неизменённый Git удалит. Сохраните его и верните на место:

```bash
cd ~/qlds
cp .env ~/qlds.env && git checkout -- .env
git pull
mv ~/qlds.env .env
```

**Один раз, если папки `ffa/`, `duel/` и другие ещё лежат в корне:** теперь они
в `servers/`, но файлы `secret.cfg` Git не переносит. Выполните всё сразу, пока
никто не играет: игровой контейнер, который перезапустится до
`docker compose up -d`, не найдёт своих файлов.

```bash
cd ~/qlds
git pull
for s in ffa instagib_ffa_pql duel tdm; do
  [ -f "$s/secret.cfg" ] && mv "$s/secret.cfg" "servers/$s/"
done
rmdir ffa instagib_ffa_pql duel tdm      # только пустые папки, об уже исчезнувших сообщит
docker compose up -d                     # пересоздаёт работающие серверы
docker compose --profile all rm -f       # убирает остановленные контейнеры со старыми путями
```

Если установлено [управление серверами](monitor/README.md#управление-серверами),
повторите `sudo python3 control/control.py install`. Для [серверов из панели](#серверы-из-панели)
это нужно сделать до `docker compose up -d`: служба перенесёт новый тег в их описание.

Откат — вернуть прежний тег в `x-ql-image` и выполнить те же команды: старые
версии остаются в GHCR.

### Локальная сборка

Вместо скачивания, например чтобы попробовать изменение:
```bash
docker build -t ghcr.io/fan4metal/qlds:1.0.0 .   # тег, который указан в compose.yml
docker compose up -d
```

Сборка качает полный сервер (~1 ГБ) и требует около 4 ГБ свободного места.
steamcmd часто падает на первой загрузке после самообновления с ошибкой
`Missing configuration`; Dockerfile повторяет загрузку. Освободить место после
сборки можно через `docker builder prune -af` (но не
`docker system prune --volumes` — это удалит том базы `qlds_redis`).

## Мониторинг (по желанию)

Закрытая веб-панель для хоста, на котором работают серверы. По умолчанию выключена,
игровые серверы от неё не зависят.

![Обзор панели на демонстрационных данных](monitor/screenshot.png)

- карточка каждого сервера: игроки, карта, пинг, загрузка CPU и сети;
- графики трафика и онлайна от 5 минут до 30 дней;
- журнал атак, перегрузки CPU и потерь связи;
- уникальные игроки и их география, обезличенная сводка в CSV;
- уведомления в Telegram об атаках, молчащих серверах и массовых отключениях, ответы бота на команды
  (настраиваются отдельно).
- интерфейс на русском и английском, язык переключается в шапке.

Для включения задайте `MONITORING=1` в `.env` и запустите проект заново. Работающие
игровые серверы при этом один раз пересоздаются, поэтому делайте это между матчами.

```bash
docker compose up -d --build
docker compose exec -T monitor python bootstrap.py   # покажет пароль
```

Панель доступна только на `127.0.0.1:8787` самого сервера. Откройте с компьютера
SSH-туннель, затем адрес <http://127.0.0.1:8787/>, логин `admin`.

```bash
ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@host
```

Не закрывайте это окно, пока смотрите панель. Чтобы туннель открывался вместе с обычной
SSH-сессией, [пропишите его в файле `config`](monitor/README.md#туннель-через-файл-config).
Что делать с пустой страницей, описано
в [руководстве](monitor/README.md#как-открыть-панель).

Ещё два источника данных тоже необязательны. Трафик и атаки измеряет фильтр
[xdp-rate-limit-smart](https://github.com/Fan4Metal/xdp-rate-limit-smart), установленный
на хосте, а отклонённые адреса даёт геоблокировка с `GEOBLOCK_SAMPLE=1`.

Из панели можно запускать, останавливать, настраивать и создавать игровые серверы. Возможность
выключена, пока на хосте не установлена небольшая служба:
`sudo python3 control/control.py install`. После этого делать это сможет каждый,
кто знает пароль панели.

Для отключения выполните `docker compose rm -sf monitor`, задайте `MONITORING=0`
и выполните `docker compose up -d`. Накопленная история остаётся в томе `monitor-data`.

[Подробное руководство: настройки, хранение данных, метрики, неполадки](monitor/README.md).

## Лицензия / благодарности

Собрано на базе фреймворка
[Quake Live Server Standards](https://github.com/quakelive-server-standards/quakelive-server-standards) и
[minqlx](https://github.com/MinoMino/minqlx). Quake Live — торговая марка
id Software / ZeniMax.
