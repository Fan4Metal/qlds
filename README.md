# Quake Live Dedicated Server

**English** · [Русский](README.ru.md)

Dockerized [Quake Live](https://store.steampowered.com/app/282440/Quake_Live/)
dedicated servers with [minqlx](https://github.com/MinoMino/minqlx) plugins and
a Redis backend, on this repository's own image `ghcr.io/fan4metal/qlds` (see
[Server image](#server-image)) and configs from the
[Quake Live Server Standards](https://github.com/quakelive-server-standards/quakelive-server-standards). Multiple servers are provided, sharing one Redis and one Steam Workshop
volume:

| Server | Ruleset | Config | Profile |
|--------|---------|--------|---------|
| `ffa` | Classic Free-For-All | [servers/ffa/](servers/ffa/) | `ffa` (or `ffa_all`, `all`) |
| `instagib_ffa_pql` | PQL Instagib FFA (custom factory) | [servers/instagib_ffa_pql/](servers/instagib_ffa_pql/) | `instagib` (or `ffa_all`, `all`) |
| `duel` | Duel (stock, no gameplay mods) | [servers/duel/](servers/duel/) | `duel` (or `all`) |
| `tdm` | Team Deathmatch (stock, no gameplay mods) | [servers/tdm/](servers/tdm/) | `tdm` (or `all`) |
| `ctf` | Capture the Flag (stock, no gameplay mods) | [servers/ctf/](servers/ctf/) | `ctf` (or `all`) |
| `ca` | Clan Arena (stock, no gameplay mods) | [servers/ca/](servers/ca/) | `ca` (or `all`) |

All servers are defined in [compose.yml](compose.yml) and gated by Compose
profiles: `ffa`, `instagib`, `duel`, `tdm`, `ctf`, `ca` (one server each), `ffa_all` (both FFA
servers), or `all` (every server). Which ones start by default is set by
`COMPOSE_PROFILES` in `.env` — `ffa` in the template (see
[Running the servers](#running-the-servers)).

## Contents

- [One-script installation](#one-script-installation)
- [Requirements](#requirements)
- [Quick start](#quick-start)
  - [Running the servers](#running-the-servers)
- [Configuration layout](#configuration-layout)
- [Secrets & personal data](#secrets--personal-data)
- [Servers made in the panel](#servers-made-in-the-panel)
- [Ports](#ports)
- [Geo-blocking (host firewall)](#geo-blocking-host-firewall)
- [Maps & Steam Workshop](#maps--steam-workshop)
  - [How downloading works](#how-downloading-works)
- [Administration](#administration)
  - [Steam connection](#steam-connection)
- [Stats & ELO (qlstats.net)](#stats--elo-qlstatsnet)
- [Data & persistence](#data--persistence)
  - [Backup & restore the Redis database](#backup--restore-the-redis-database)
  - [Crash logs](#crash-logs)
- [Server image](#server-image)
  - [How publishing works](#how-publishing-works)
  - [Releasing a new image](#releasing-a-new-image)
  - [Updating the servers](#updating-the-servers)
  - [Building locally](#building-locally)
- [Monitoring (optional)](#monitoring-optional)
- [License / credits](#license--credits)

## One-script installation

For a clean VPS with Ubuntu 24.04 or Debian 13, x86_64, 1 GB of memory and 5 GB of free
disk space:

```bash
curl -fsSL https://raw.githubusercontent.com/Fan4Metal/qlds/master/install.sh -o install.sh
sudo bash install.sh
```

It asks for your SteamID64 and whether you want the filter and the geo-block, then installs:

- Docker, if there is none;
- the project in `/opt/qlds`, with the images and the maps;
- the [panel](monitor/README.md) and the service that controls the servers;
- the [XDP filter](https://github.com/Fan4Metal/xdp-rate-limit-smart) against floods. If the
  connection breaks with it, it is switched off again.

At the end it prints the command for the SSH tunnel, the address of the panel and the
password. The servers are made there, with the button "Create a server".

| Command | What it does |
|---------|--------------|
| `sudo bash /opt/qlds/install.sh --info` | How to open the panel, once more |
| `sudo bash /opt/qlds/install.sh --update` | New version. Running games are left alone. The panel has a button for it, except for the filter |
| `sudo bash /opt/qlds/install.sh --add-filter` | Installs the XDP filter, if it was left out at first. The panel has a button for it too |
| `sudo bash /opt/qlds/install.sh --uninstall` | Removes it all, asks about the data separately |

- A second run goes on where the first one stopped and overwrites no settings or passwords.
- Without questions: `sudo bash install.sh --yes --owner 7656119XXXXXXXXXX`, with `--no-filter`
  or `--geoblock` if you like. The log is `/var/log/qlds-install.log`.
- Debian 12 and newer versions of Ubuntu should work too, but nobody has tried them yet.
- On Ubuntu 22.04 the panel works, but the filter does not: its libbpf is too old.
- Containers (OpenVZ, LXC) do not fit, a virtual machine (KVM) does.
- Your address is put on the whitelist of the filter during the installation.

The rest of this page is about the installation by hand and all the settings.

## Requirements

- [Docker](https://docs.docker.com/get-docker/) and the Docker Compose plugin 2.20 or newer
- Open the following ports on your host/firewall (see [Ports](#ports))

## Quick start

```bash
# 1. Provide your secrets and access list (all are git-ignored)
cp servers/ffa/secret.cfg.example servers/ffa/secret.cfg
cp servers/instagib_ffa_pql/secret.cfg.example servers/instagib_ffa_pql/secret.cfg
cp servers/duel/secret.cfg.example servers/duel/secret.cfg
cp servers/tdm/secret.cfg.example servers/tdm/secret.cfg
cp servers/ctf/secret.cfg.example servers/ctf/secret.cfg
cp servers/ca/secret.cfg.example servers/ca/secret.cfg
cp access.txt.example access.txt
cp .env.example .env

# 2. Edit the secret.cfg files -> set passwords, your SteamID64 (qlx_owner) and hostname
# 3. Edit access.txt           -> set your SteamID64 as admin

# 4. Start it (this starts FFA only; see "Running the servers" for the others)
docker compose up -d

# View logs / follow startup
docker compose logs -f ffa      # Docker keeps the last 30 MB of every server
```

Stop with `docker compose down` (Redis data survives in the `redis` volume).

### Running the servers

Each game server has its own Compose **profile** — `ffa`, `instagib`, `duel`,
`tdm`, `ctf` and `ca`.
The two FFA servers also share `ffa_all`, and every server belongs to `all`.
(`redis` and the `workshop` init service have no profile, so they always run.)
Choose what starts:

```bash
docker compose --profile ffa up -d          # FFA only
docker compose --profile instagib up -d     # instagib only
docker compose --profile duel up -d         # duel only
docker compose --profile tdm up -d          # TDM only
docker compose --profile ctf up -d          # CTF only
docker compose --profile ca up -d           # CA only
docker compose --profile ffa_all up -d      # both FFA servers (ffa + instagib)
docker compose --profile all up -d          # every server
```

The default for a plain `docker compose up -d` (no `--profile`) comes from
`COMPOSE_PROFILES` in `.env`, `ffa` in the template. Change it to start
something else by default:

```dotenv
# .env
COMPOSE_PROFILES=all        # all servers; or `duel`, or `ffa,duel`, etc.
```

A CLI `--profile` overrides the `.env` value. Note that starting a different
profile set does **not** stop servers already running from a previous set — stop
those explicitly, e.g. `docker compose --profile all down` or
`docker compose stop duel`.

A server stopped by hand stays stopped after a reboot of the host too. The next
`docker compose up -d` starts it again if its profile is in `COMPOSE_PROFILES`: to
turn a server off for good, remove the profile there and run
`docker compose rm -sf duel`. Its settings stay in `servers/`.

## Configuration layout

Each server keeps its config in its own directory ([servers/ffa/](servers/ffa/),
[servers/instagib_ffa_pql/](servers/instagib_ffa_pql/), [servers/duel/](servers/duel/), [servers/tdm/](servers/tdm/),
[servers/ctf/](servers/ctf/), [servers/ca/](servers/ca/)) with the same file
layout; the [minqlx-plugins/](minqlx-plugins/) directory,
[workshop.txt](workshop.txt) and `access.txt` are shared. The table below shows
the FFA server; the other servers mirror it.

| File | Purpose |
|------|---------|
| [compose.yml](compose.yml) | All game-server services (each behind a Compose profile), shared `workshop`/`redis`, volumes |
| `.env` | Settings of this host (git-ignored; template [.env.example](.env.example)). Default Compose profiles — which servers a plain `docker compose up` starts |
| [servers/ffa/server.cfg](servers/ffa/server.cfg) | QLDS standards base config (Redis, floodprotect, master) |
| [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg) | Gameplay: map cycle, voting, warmup, branding, minqlx |
| `servers/ffa/secret.cfg` | **Secrets & personal data** (git-ignored) — passwords, `qlx_owner`, hostname, branding |
| [servers/ffa/secret.cfg.example](servers/ffa/secret.cfg.example) | Template for `secret.cfg` |
| [servers/ffa/mappool.txt](servers/ffa/mappool.txt) | Map rotation pool |
| [workshop.txt](workshop.txt) | Steam Workshop item IDs to download, **shared by all servers** |
| [minqlx-plugins/](minqlx-plugins/) | minqlx Python plugins, **shared by all servers** (duel, TDM, CTF and CA skip `weaponspawnfixer`, `uberstats`, `pummel`) |
| `access.txt` | admin / mod / ban list (git-ignored; also modified by the server at runtime), shared by all servers |
| [access.txt.example](access.txt.example) | Template for `access.txt` |
| [Dockerfile](Dockerfile) | The server image all game servers run (see [Server image](#server-image)) |
| [geoblock/geoblock.conf](geoblock/geoblock.conf) | Allowed countries and protected ports of the host firewall (see [Geo-blocking](#geo-blocking-host-firewall)) |
| `geoblock/panel.conf` | Countries chosen in the panel, stronger than `geoblock.conf` (git-ignored, written by the control service) |
| `geoblock/allow.txt` | Addresses the firewall always lets through (git-ignored; template [geoblock/allow.txt.example](geoblock/allow.txt.example)) |

The instagib server adds one file the FFA server does not need — a custom game
factory, [servers/instagib_ffa_pql/instagib_ffa_pql.factories](servers/instagib_ffa_pql/instagib_ffa_pql.factories)
(the PQL Instagib ruleset), mounted into `baseq3/scripts/` where Quake Live
loads `*.factories`. The duel, TDM, CTF and CA servers need no such file — they run the
**stock `duel`, `tdm`, `ctf` and `ca` factories** with no gameplay cvars, so they play
vanilla. For the same reason they are the servers that pin their plugin list:
`qlx_plugins` in [servers/duel/autoexec.cfg](servers/duel/autoexec.cfg),
[servers/tdm/autoexec.cfg](servers/tdm/autoexec.cfg), [servers/ctf/autoexec.cfg](servers/ctf/autoexec.cfg) and
[servers/ca/autoexec.cfg](servers/ca/autoexec.cfg) loads every shared plugin *except* three
that do not suit a stock gametype — `weaponspawnfixer` (forces the weapon respawn
time to `g_weaponrespawn`, set to `1` on the FFA servers only, overriding what
the stock factory defines), `uberstats` (spree banners in the middle of the
screen and FFA-oriented end-of-match awards) and `pummel` (repeats the
humiliation sound and a chat line the game announces anyway). A plugin added to
[minqlx-plugins/](minqlx-plugins/) later has to be added to these lists as well,
otherwise those servers do not load it. The same list is in `QLX_PLUGINS` in
[compose.yml](compose.yml), and that one counts: a config is read too late for it. In the
panel the list is on the tab "Plugins" in the settings of a server. Each server uses a
separate Redis logical database (`qlx_redisDatabase` = `0` for FFA, `1` for
instagib, `2` for duel, `3` for TDM, `4` for CTF, `5` for CA) so bans and stats stay isolated.

`autoexec.cfg` runs at startup and, as its **last** step, executes `secret.cfg`,
so the values there override anything set earlier. This keeps all secrets and
personal identifiers in a single untracked file per server.

## Secrets & personal data

Nothing sensitive is committed. Everything private lives in git-ignored files
created from their `*.example` templates:

**`servers/ffa/secret.cfg`**, **`servers/instagib_ffa_pql/secret.cfg`**, **`servers/duel/secret.cfg`**, **`servers/tdm/secret.cfg`**, **`servers/ctf/secret.cfg`** and **`servers/ca/secret.cfg`** (one per server)
- `zmq_rcon_password` / `zmq_stats_password` — rcon & stats API passwords
- `sv_privatePassword` — password for the reserved player slots
- `qlx_owner` — your SteamID64 (minqlx refuses admin commands without it)
- `sv_hostname`, `qlx_serverBrandTopField`, `qlx_serverBrandBottomField` — server name & branding
- `sv_tags` (optional, commented out by default) — extra server-browser tags

Give each server a distinct `sv_hostname` so they are told apart in the server
browser.

**`access.txt`** (shared by all servers)
- Your SteamID64 marked as `admin`

Find your SteamID64 at [steamid.io](https://steamid.io/).

## Servers made in the panel

The [monitoring panel](monitor/README.md#управление-серверами) can make servers itself, any
number of the same mode. Each of them is a folder `instances/<mode>-<port>`, which is
git-ignored. The mode, the maps and the plugins are shared with `servers/<mode>`, so updates
of the project reach them too.

The panel can also give any server, of `compose.yml` too, a list of maps and Steam Workshop items of its own. They are kept in
`instances/<server>/`, the files of the project stay as they are.

The control service describes all this in `instances/compose.json`. For plain
`docker compose` to see it, add the file and the profile to `.env` once:

```dotenv
COMPOSE_FILE=compose.yml:instances/compose.json
COMPOSE_PROFILES=ffa,instances
```

The panel works without it, but `docker compose up -d` does not update the image of these
servers, `docker compose down` does not stop them, and `docker compose up -d` gives a server
with maps of its own the list of the project again.

## Ports

| Server | Port | Proto | Purpose |
|--------|------|-------|---------|
| `ffa` | 27960 | UDP | Game traffic |
| `ffa` | 27960 | TCP | ZMQ stats |
| `ffa` | 28960 | TCP | ZMQ rcon |
| `instagib_ffa_pql` | 27961 | UDP | Game traffic |
| `instagib_ffa_pql` | 27961 | TCP | ZMQ stats |
| `instagib_ffa_pql` | 28961 | TCP | ZMQ rcon |
| `duel` | 27962 | UDP | Game traffic |
| `duel` | 27962 | TCP | ZMQ stats |
| `duel` | 28962 | TCP | ZMQ rcon |
| `tdm` | 27963 | UDP | Game traffic |
| `tdm` | 27963 | TCP | ZMQ stats |
| `tdm` | 28963 | TCP | ZMQ rcon |
| `ctf` | 27964 | UDP | Game traffic |
| `ctf` | 27964 | TCP | ZMQ stats |
| `ctf` | 28964 | TCP | ZMQ rcon |
| `ca` | 27965 | UDP | Game traffic |
| `ca` | 27965 | TCP | ZMQ stats |
| `ca` | 28965 | TCP | ZMQ rcon |

Adjust the mappings in [compose.yml](compose.yml) if you need different external
ports.

## Geo-blocking (host firewall)

[geoblock/geoblock.sh](geoblock/geoblock.sh) drops traffic to the servers' ports
(game, stats and rcon: `27960-27975`, `28960-28975`, UDP and TCP) from every
address outside the allowed countries — Europe, Russia included, by default. It
runs on the Linux host (VPS), not in a container, and needs `ipset`, `iptables`
and `curl` (`apt install ipset iptables curl`).

The easy way is the [monitoring panel](monitor/README.md): tab "Geography", button "Set up". It turns
the geo-block on and off, sets the open countries and the exceptions, and installs
the packages if they are missing. The same by hand:

```bash
sudo bash geoblock/geoblock.sh install   # rules now, at every boot / Docker start, lists refreshed weekly
sudo bash geoblock/geoblock.sh apply     # apply an edit of geoblock.conf or allow.txt (downloads only new countries)
sudo bash geoblock/geoblock.sh status    # loaded networks, rules with drop counters, timer
sudo bash geoblock/geoblock.sh update    # download fresh lists and re-apply right away
sudo bash geoblock/geoblock.sh uninstall # take it all away
```

- **Why not ufw / INPUT:** Docker publishes ports by DNAT, so their traffic
  goes through `FORWARD` and never reaches ufw. The rules live in Docker's own
  `DOCKER-USER` chain (and in `INPUT` for IPv6, which reaches the containers
  through `docker-proxy`).
- **Countries, ports, always-allowed hosts:** [geoblock/geoblock.conf](geoblock/geoblock.conf).
  Country lists come from [ipdeny.com](https://www.ipdeny.com/), or from
  [ipverse](https://github.com/ipverse/country-ip-blocks) when that is out of reach, and are cached
  in `/var/lib/qlds-geoblock`, so a reboot works without network.
- **Changing the countries:** `GEOBLOCK_COUNTRIES` lists the *allowed*
  countries (ISO 3166 two-letter codes, lower case, space separated): add a
  code to let a country in, remove it to shut it out. Then, on every server
  running geoblock, `git pull` and `sudo bash geoblock/geoblock.sh apply`: it
  downloads the lists of new countries only, and removed ones drop out of the
  rules at once.
- **A choice made in the panel** is kept in the git-ignored `geoblock/panel.conf` and is
  stronger than `GEOBLOCK_COUNTRIES` here. Delete that file and apply to go back.
- **Exceptions:** copy [geoblock/allow.txt.example](geoblock/allow.txt.example)
  to `geoblock/allow.txt` (git-ignored) and list IPs/networks to let through,
  e.g. your own address when abroad, then `sudo bash geoblock/geoblock.sh apply`.
  Private networks (LAN, Tailscale) and `qlstats.net` are always allowed.
- Only connections **to** these ports are checked: the servers' own traffic to
  Steam, the Workshop and qlstats is untouched.
- **Server browsers:** Steam keeps one master list for the whole world, so the
  servers stay registered there — it cannot be told to hide them by region. But
  a browser only gets addresses from the master; name, map, players and ping it
  queries from each server directly, on the very game port that is blocked. So
  outside the allowed countries the servers do not answer: browsers there leave
  them out or show them as unreachable, without details.
- **Server-list sites** behave the same way depending on where their poller
  runs. [ql.syncore.org](https://ql.syncore.org/) polls from outside Europe and
  drops the servers; to keep them there, add its poller's address to
  `geoblock/allow.txt`. Lists that poll from Europe keep showing them.
- A failed download or a bad entry never leaves a half-built list: the previous
  rules stay in place.
- After changing a port mapping in [compose.yml](compose.yml), update
  `GEOBLOCK_PORTS` and re-apply.

## Maps & Steam Workshop

- The rotation pool is [servers/ffa/mappool.txt](servers/ffa/mappool.txt) (one `map|factory` per line).
- The plugin [map_cooldown](minqlx-plugins/map_cooldown.py) can reject votes
  (`callvote map`) for a map played to the end during the next few matches, but
  for 8 hours at most. It is off (`0`) by default: set the number of matches in
  `qlx_mapCooldownMatches` in [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg).
  `!recent` lists such maps.
- Custom maps come from the Steam Workshop; their IDs are listed in
  [workshop.txt](workshop.txt).

### How downloading works

The Quake Live server has a **built-in** downloader that fetches `workshop.txt`
items on startup, but it is notoriously unreliable in containers — it commonly
hangs at `Waiting on Workshop downloads: 0.00%` or fails with
`Download item … failed with EResult code 2`.

To avoid that, a one-shot **`workshop` init service** (see [compose.yml](compose.yml))
uses `steamcmd` — the standalone, reliable Steam downloader — to fetch every ID
from `workshop.txt` into a shared `steamapps` Docker volume *before* the game
server starts. The download logic lives in
[scripts/download-workshop.sh](scripts/download-workshop.sh). The QL server then
mounts that volume read-only; the manifest steamcmd writes marks the items as
installed, so the server skips its own (broken) download.

- The **first** `docker compose up` takes longer while steamcmd fetches content;
  later runs are fast because steamcmd skips items already in the volume.
- To add a map: put its Workshop ID in `workshop.txt`, add the map to
  `mappool.txt`, and restart.
- To force a re-download: `docker compose down` then
  `docker volume rm qlds_steamapps`.
- No Workshop binaries are stored in the repo.

## Administration

Use minqlx commands in-game (default prefix `!`). A few common ones:

- `!help` — list commands
- `!map <name> <factory>` — change map (e.g. `!map campgrounds ffa`)
- `!ban <id>` / `!kick <id>` — moderation
- `!setperm <id> <level>` — the permission level of a player, from 0 to 5
- `!reload_access` — reload `access.txt` after editing it

The monitoring panel does the same with the button «Права и баны» (Permissions
and bans) on the tab with the players: minqlx levels and bans for chosen servers,
and the roles in `access.txt`. The file is mounted read-only and shared by all
servers. The game reads it again at every change of the map.

### Steam connection

A server shows up in server browsers only while it is logged on to Steam. If
it drops out of the list although it still answers queries, look for
`Failed to connect to Steam servers` in `docker compose logs`, and for the
address it keeps retrying in `/home/steam/Steam/logs/connection_log_<port>.txt`
inside the container.

The image carries no Steam client state, so on each start the server's Steam
client asks Steam for its current connection servers (CMs). The
`quakeliveserverstandards/ql-server` image used before shipped a cached CM list
from 2022; when its first entry, `155.133.250.139`, went dead in December 2026,
the client retried only that address and never logged on again.

## Stats & ELO (qlstats.net)

[qlstats.net](https://qlstats.net) tracks player stats and provides the
per-gametype ELO that the `balance` plugin uses for `!elo` and team balancing. The config already
points at it (`qlx_balanceUrl "qlstats.net"`, `qlx_balanceUseLocal "0"`), but the
server must be **registered** so the qlstats feeder connects to it and collects
live stats.

Prerequisites (already set in this repo):

- `zmq_stats_enable "1"` and a `zmq_stats_password` (in `servers/ffa/secret.cfg`).
- The ZMQ stats port reachable from the internet. Here stats run over **TCP
  27960** (the same number as the game port), which [compose.yml](compose.yml)
  already publishes — open it on the host firewall too.

Registration:

1. On <https://qlstats.net>, click the **Add server** button (it opens the
   server registration panel; the panel's own URL may change over time).
2. Enter `<your-server-ip>:27960` and the `zmq_stats_password` from `servers/ffa/secret.cfg`.
3. Submit. The feeder connects to the stats socket; ELO appears after a few
   tracked games.

To re-check after changing settings, click the port on that page (it prefills
`server:port`), enter only the current ZMQ Stats Password and submit again. A
`can't connect` error usually means `zmq_stats_enable` is not `1`, the port is
closed, or the password / ip / port do not match.

Register each server separately, each with its own `zmq_stats_password`: the
instagib server uses **TCP 27961** (`servers/instagib_ffa_pql/secret.cfg`), the duel
server **TCP 27962** (`servers/duel/secret.cfg`), the TDM server **TCP 27963**
(`servers/tdm/secret.cfg`), the CTF server **TCP 27964** (`servers/ctf/secret.cfg`) and the CA
server **TCP 27965** (`servers/ca/secret.cfg`).

## Data & persistence

Two named Docker volumes hold state:

- `redis` — minqlx's database (permissions, bans, stats)
- `steamapps` — downloaded Steam Workshop content

To wipe them:

```bash
docker compose down
docker volume rm qlds_redis qlds_steamapps   # names may be prefixed by your project dir
```

### Backup & restore the Redis database

```bash
bash scripts/backup-redis.sh            # writes backups/redis-<timestamp>.rdb
bash scripts/restore-redis.sh <file>    # stops the stack, restores, restarts
```

The backup issues a synchronous `SAVE` first so the snapshot is current;
restore swaps the file directly into the `qlds_redis` volume while the stack is
down (creating the volume first if needed, so it also works on a fresh server).
Backups (`backups/`, `*.rdb`) are git-ignored.

With the monitoring panel and its control service there is a backup of everything in
one file: settings and passwords of the servers, Redis, the data of the panel. Make and
download it in the panel, or run it on the host:

```bash
sudo python3 control/backup.py create           # writes backups/qlds-<timestamp>.tar.gz
sudo python3 control/backup.py restore <file>   # stops the servers, restores, starts the panel
```

### Crash logs

Docker restarts a crashed server, but its log is lost when the container is created
again, e.g. by an update. The [server control](monitor/README.md) service saves the
last 5000 lines to `crashes/<UTC time>-<server>.log`, usually with the stack trace of
the engine at the end. It works without the dashboard, too:

```bash
sudo python3 control/control.py install   # also after an update of the project
ls crashes/
```

A stop or restart by hand is not a crash. If a server crashes again within two
minutes, only the first log is kept. The newest 50 files stay. The panel shows them
with the button «Журнал» (Log) of a server. Lines with passwords are cut out, but
names and addresses of players remain, so look through a file before you share it. The
folder is git-ignored.

## Server image

Every game server runs `ghcr.io/fan4metal/qlds`, built from the
[Dockerfile](Dockerfile) by [.github/workflows/image.yml](.github/workflows/image.yml)
and published on GitHub Container Registry. Its tag is set once, in
`x-ql-image` at the top of [compose.yml](compose.yml).

- **Contents:** the Quake Live dedicated server, minqlx (pinned commit), the
  stock minqlx plugins as a fallback for when no plugins directory is mounted,
  and the plugins' Python dependencies from Debian 12 packages. No steamcmd,
  compiler or Steam client state.
- **Size:** about 2.3 GB on disk, 1.05 GB to download, against 3.7 GB and
  1.5 GB for the `quakeliveserverstandards/ql-server` image it replaced.
- **Layout:** the same as that image (user `steam`, server in `/home/steam/ql`),
  and the same environment variables (`NET_PORT`, `SV_HOSTNAME`,
  `QLX_PLUGINS`, …; see [servers/ffa/autoexec.cfg](servers/ffa/autoexec.cfg)).
- **Stopping:** the server never exits on SIGTERM, so the image stops it with
  SIGKILL straight away; `docker compose stop` takes under a second.

### How publishing works

[.github/workflows/image.yml](.github/workflows/image.yml) runs on GitHub
Actions; nothing is built on your machine or on the servers.

| Event | Result |
|-------|--------|
| push of a tag `image-vX.Y.Z` | build and **publish** to GHCR |
| pull request touching `Dockerfile`, `.dockerignore` or the workflow | build only, as a check |
| any other push to master | nothing |

- **Tags:** `image-v1.2.3` publishes `1.2.3`, `1.2`, `1` and `latest`.
- **Credentials:** the workflow logs in to `ghcr.io` with the built-in
  `GITHUB_TOKEN` (`packages: write`); no secrets to set up.
- **Visibility:** the package is linked to this public repository (same name,
  `org.opencontainers.image.source` label), so it is public: servers pull it
  without `docker login`.
- **No build cache** on purpose: every release downloads the current QLDS and
  Debian packages instead of reusing old layers. A build takes 2–3 minutes.
- Runs: the repository's Actions tab or `gh run list --workflow=image.yml`.
  Published versions: <https://github.com/Fan4Metal/qlds/pkgs/container/qlds>.

### Releasing a new image

```bash
# 1. Change the Dockerfile (version pins are at the top of each stage), commit, push.
#    To try it first, open a pull request: the workflow builds it without publishing.
# 2. Tag and push the tag; Actions builds and publishes it.
git tag -a image-v1.0.1 -m "Server image 1.0.1"
git push origin image-v1.0.1
gh run watch
# 3. Move the servers to it: set the tag in x-ql-image at the top of compose.yml,
#    commit and push.
```

### Updating the servers

[compose.yml](compose.yml) pins an exact version, not `latest`, so the servers
change only when the tag in `x-ql-image` changes. On each server:

```bash
cd ~/qlds
git pull                     # brings the new tag in compose.yml
docker compose pull
docker compose up -d
docker image prune -f        # drop the previous image (matters on small disks)
```

**Once, if `.env` is still in Git** (`git ls-files .env` shows it): it belongs to the host
now, the repository keeps only the template `.env.example`. A changed file stops
`git pull`, an unchanged one gets deleted. Save it and put it back:

```bash
cd ~/qlds
cp .env ~/qlds.env && git checkout -- .env
git pull
mv ~/qlds.env .env
```

**Once, if your checkout still has `ffa/`, `duel/` and the others in the root:**
they are in `servers/` now, but Git does not move your `secret.cfg` files. Do it
all at once while nobody is playing, because a game container that restarts
before `docker compose up -d` does not find its files:

```bash
cd ~/qlds
git pull
for s in ffa instagib_ffa_pql duel tdm; do
  [ -f "$s/secret.cfg" ] && mv "$s/secret.cfg" "servers/$s/"
done
rmdir ffa instagib_ffa_pql duel tdm      # only empty folders; those already gone are reported
docker compose up -d                     # recreates the running servers
docker compose --profile all rm -f       # drops stopped containers with the old paths
```

With [server control](monitor/README.md) installed, repeat
`sudo python3 control/control.py install`. For
[servers made in the panel](#servers-made-in-the-panel) do it before `docker compose up -d`:
the service puts the new tag into their description.

To roll back, put the previous tag back in `x-ql-image` and run the same
commands: old versions stay in GHCR.

### Building locally

Instead of pulling, e.g. to try a change:
```bash
docker build -t ghcr.io/fan4metal/qlds:1.0.0 .   # the tag compose.yml names
docker compose up -d
```

The build downloads the full server (~1 GB) and needs about 4 GB free. steamcmd
often fails its first download after updating itself with `Missing
configuration`; the Dockerfile retries it. Reclaim build space with
`docker builder prune -af` (never `docker system prune --volumes` — it would
delete the `qlds_redis` database volume).

## Monitoring (optional)

A private web dashboard for the host the servers run on. It is off by default, and
the servers do not depend on it.

![Overview of the dashboard with sample data](monitor/screenshot.png)

- a card per server with players, map, ping, CPU and network load;
- traffic and player charts from 5 minutes to 30 days;
- a journal of attacks, CPU saturation and lost connections;
- unique players and their geography, with an anonymous CSV summary;
- optional Telegram messages about attacks, silent servers and mass disconnects, and answers to bot commands.
- English and Russian interface, switched in the header.

To enable it, set `MONITORING=1` in `.env` and start the project again. This
recreates the running game servers once, so do it between matches.

```bash
docker compose up -d --build
docker compose exec -T monitor python bootstrap.py   # prints the password
```

The dashboard listens on `127.0.0.1:8787` of the server only. Open an SSH tunnel from
your computer, then go to <http://127.0.0.1:8787/> and log in as `admin`.

```bash
ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@host
```

Keep that window open while you use the dashboard. To open the tunnel with every
regular SSH session instead, add `LocalForward 127.0.0.1:8787 127.0.0.1:8787` to the
server's section in `~/.ssh/config`. If a tunnel to another server already holds port
8787, you will see that server's dashboard and your password will not work: use a
different local port, such as `-L 127.0.0.1:8788:127.0.0.1:8787`. If the page comes up
empty, the web protection of your antivirus may be cutting the responses: add
`127.0.0.1` to its exclusions.

Two more data sources are optional, too. Traffic and attacks come from
[xdp-rate-limit-smart](https://github.com/Fan4Metal/xdp-rate-limit-smart) installed on
the host, and denied addresses from the geo-blocking rules with `GEOBLOCK_SAMPLE=1`.

The dashboard can also start, stop, configure and create game servers. This is off until you
install a small service on the host: `sudo python3 control/control.py install`. Whoever
knows the password of the dashboard can then do all this.

To turn monitoring off, run `docker compose rm -sf monitor`, set `MONITORING=0` and run
`docker compose up -d`. The collected history stays in the `monitor-data` volume.

[Full guide: settings, data storage, metrics, troubleshooting (Russian)](monitor/README.md).

## License / credits

Built on the [Quake Live Server Standards](https://github.com/quakelive-server-standards/quakelive-server-standards)
framework and [minqlx](https://github.com/MinoMino/minqlx). Quake Live is a
trademark of id Software / ZeniMax.
