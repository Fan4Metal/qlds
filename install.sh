#!/usr/bin/env bash
# Installs the monitoring panel for Quake Live servers, the service that makes and controls
# them, and the XDP filter against floods, on a clean Ubuntu 24.04+ or Debian 12+:
#
#   curl -fsSL https://raw.githubusercontent.com/Fan4Metal/qlds/master/install.sh -o install.sh
#   sudo bash install.sh
#
# The servers themselves are made in the panel afterwards. A second run goes on where the
# first one stopped and overwrites no settings, passwords or data.
#
#   sudo bash /opt/qlds/install.sh --info        how to open the panel
#   sudo bash /opt/qlds/install.sh --update      new version, running games are left alone
#   sudo bash /opt/qlds/install.sh --add-filter  the XDP filter, if it was left out at first
#   sudo bash /opt/qlds/install.sh --uninstall   asks about the data separately
#
# Without questions:
#   sudo bash install.sh --yes --owner 7656119XXXXXXXXXX [--no-filter] [--geoblock] [--lang en]
set -Eeuo pipefail
umask 022

DIR=/opt/qlds
FILTER_DIR=/opt/xdp-rate-limit-smart
STATE=/etc/qlds-install.conf
LOG=/var/log/qlds-install.log
# Other sources are for tests.
REPO=${QLDS_REPO:-https://github.com/Fan4Metal/qlds.git}
REF=${QLDS_REF:-master}
FILTER_REPO=${QLDS_FILTER_REPO:-https://github.com/Fan4Metal/xdp-rate-limit-smart.git}
FILTER_REF=${QLDS_FILTER_REF:-main}
PANEL=8787
ROLLBACK=qlds-filter-rollback

# Answers, empty while unknown. They are kept in $STATE for a second run.
UI='' OWNER='' FILTER='' GEOBLOCK='' IFACE=''
YES=0 ACTION=install
CHILD='' STEP='' STEPS=0 TOTAL=0 NOTES=()
TTY=0; [[ -t 1 ]] && TTY=1

# --- Texts: every one is given in Russian and in English -------------------------------------

t() { if [[ $UI == ru ]]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }
say() { printf '%s\n' "$(t "$1" "$2")"; }
warn() { printf '  ! %s\n' "$(t "$1" "$2")"; }
# Repeated at the end, where it is seen.
note() { warn "$1" "$2"; NOTES+=("$(t "$1" "$2")"); }
# The control service looks for the English word.
die() { trap - ERR; printf '\n%s %s\n' "$([[ $ACTION == add-filter ]] && echo ERROR: || t 'ОШИБКА:' 'ERROR:')" "$(t "$1" "$2")" >&2; exit 1; }
step() {
    STEP=$(t "$1" "$2"); STEPS=$((STEPS + 1))
    printf '\n[%d/%d] %s\n' "$STEPS" "$TOTAL" "$STEP"
    printf '\n=== %s\n' "$STEP" >>"$LOG"
}

fail() {
    local code=$1
    trap - ERR
    {
        printf '\n%s «%s» (%s)\n' "$(t 'Не получилось:' 'Failed:')" "$STEP" "$code"
        printf '%s\n' "$(t 'Последние строки журнала:' 'The last lines of the log:')"
        tail -n 15 "$LOG" | sed 's/^/    /'
        printf '\n%s %s\n' "$(t 'Весь журнал:' 'The whole log:')" "$LOG"
        printf '%s sudo bash %s\n' "$(t 'Когда причина устранена, продолжить:' 'To go on when it is solved:')" "$(command_again)"
        [[ $ACTION != add-filter ]] || printf 'ERROR: %s\n' "$(t "Установка прервалась, подробности в $LOG." "The installation stopped, see $LOG.")"
    } >&2
    # An update must not take it for installed.
    if [[ $ACTION == add-filter ]]; then FILTER=0; save_state; fi
    exit 1
}
command_again() {
    local file
    file=$(readlink -f "$0" 2>/dev/null || true)
    [[ -f $file ]] || file=install.sh
    printf '%s%s' "$file" "$([[ $ACTION == install ]] || printf ' --%s' "${ACTION%-continue}")"
}

stop_tree() {
    local child
    for child in $(pgrep -P "$1"); do stop_tree "$child"; done
    kill "$1" 2>/dev/null || true
}
interrupted() {
    trap - ERR INT TERM
    [[ -z $CHILD ]] || stop_tree "$CHILD"
    printf '\n%s\n' "$(t 'Прервано. Повторный запуск продолжит с этого места.' 'Interrupted. Another run goes on from here.')" >&2
    exit 130
}

# Runs a command with its output in the log, and the time on the screen.
run() {
    printf '+ %s\n' "$*" >>"$LOG"
    if (( ! TTY )); then quiet "$@"; return; fi
    local start=$SECONDS code=0 passed
    quiet "$@" & CHILD=$!
    while kill -0 "$CHILD" 2>/dev/null; do
        passed=$((SECONDS - start))
        (( passed < 2 )) || printf '\r    %d:%02d ' $((passed / 60)) $((passed % 60))
        sleep 0.2
    done
    wait "$CHILD" || code=$?
    CHILD=''
    printf '\r\033[K'
    return "$code"
}

# Only the script itself reports a failure, not every shell below it.
quiet() { (trap - ERR INT TERM; "$@") >>"$LOG" 2>&1 </dev/null; }
# The same for a download: a server that does not answer once is no reason to stop.
fetch() {
    local try
    for try in 1 2 3; do
        if run "$@"; then return 0; fi
        (( try < 3 )) || return 1
        printf '    %s\n' "$(t 'Не загрузилось, пробую ещё раз' 'The download failed, trying again')"
        sleep $((try * 10))
    done
}

has_terminal() { { : </dev/tty; } 2>/dev/null; }
# question RU EN: the answer is in REPLY.
question() { printf '%s ' "$(t "$1" "$2")" >/dev/tty; IFS= read -r REPLY </dev/tty || die 'Нет ответа.' 'No answer.'; }
# agree RU EN DEFAULT(1|0): the answer is the exit code.
agree() {
    local hint
    if (( $3 )); then hint='[Y/n]'; else hint='[y/N]'; fi
    while :; do
        question "$1 $hint" "$2 $hint"
        case ${REPLY,,} in
            '') (( $3 )); return ;;
            y|yes|д|да) return 0 ;;
            n|no|н|нет) return 1 ;;
        esac
    done
}

# --- Facts about the host --------------------------------------------------------------------

have() { command -v "$1" >/dev/null 2>&1; }
# The version apt would install, without the epoch.
candidate() { apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/ && $2 != "(none)" {sub(/^[0-9]+:/, "", $2); print $2; exit}'; }
newer() { [[ -n $1 ]] && dpkg --compare-versions "$1" ge "$2"; }
# The files of apt may be in use on a host that has just started.
apt_get() {
    local try
    for try in {1..30}; do
        if DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o DPkg::Lock::Timeout=600 -o Acquire::Retries=3 "$@" 2>&1 | tee "$LOG.apt"; then
            rm -f "$LOG.apt"
            return 0
        fi
        grep -qE 'Could not get lock|Unable to lock' "$LOG.apt" || break
        echo "apt is busy, waiting ($try)"
        sleep 10
    done
    rm -f "$LOG.apt"
    return 1
}

# "client-ip client-port server-ip server-port" of this SSH session. sudo hides the variable,
# the shell above still has it.
ssh_connection() {
    local pid=$$ found=${SSH_CONNECTION:-}
    while [[ -z $found && $pid -gt 1 ]]; do
        found=$(tr '\0' '\n' 2>/dev/null <"/proc/$pid/environ" | sed -n 's/^SSH_CONNECTION=//p' || true)
        pid=$(awk '/^PPid:/{print $2}' "/proc/$pid/status" 2>/dev/null || echo 1)
    done
    printf '%s' "$found"
}
private_address() { [[ $1 =~ ^(10\.|127\.|192\.168\.|169\.254\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.) || $1 == *:* ]]; }

compose() { (cd "$DIR" && docker compose "$@"); }
game_image() { sed -n 's/^x-ql-image: &ql-image //p' "$DIR/compose.yml"; }
filter_unit() { printf 'xdp-rate-limit@%s.service' "$IFACE"; }
filter_runs() { [[ -n $(systemctl list-units --plain --no-legend --state=active 'xdp-rate-limit@*.service') ]]; }
# A running filter would ban the source of a big download.
guarded() {
    if filter_runs && [[ -f $DIR/control/control.py ]]; then
        if [[ $(type -t "$1") == function ]]; then
            # For the shell that Python starts.
            export LOG
            export -f "${1?}"
            set -- bash -c '"$@"' bash "$@"
        fi
        python3 -B "$DIR/control/control.py" paused "$@"
    else
        "$@"
    fi
}

load_state() {
    local key value
    [[ -r $STATE ]] || return 0
    while IFS='=' read -r key value; do
        case $key in
            # An option of this run is stronger.
            UI|FILTER|GEOBLOCK|IFACE) [[ -n ${!key} ]] || printf -v "$key" '%s' "$value" ;;
        esac
    done <"$STATE"
    # Set up once, since then it is turned on and off in the panel.
    if [[ $GEOBLOCK == panel ]]; then
        GEOBLOCK=0
        [[ ! -f /etc/systemd/system/qlds-geoblock.service ]] || GEOBLOCK=1
    fi
}
save_state() { printf 'UI=%s\nFILTER=%s\nGEOBLOCK=%s\nIFACE=%s\n' "$UI" "$FILTER" "$GEOBLOCK" "$IFACE" >"$STATE"; }

# --- Steps -----------------------------------------------------------------------------------

choose_language() {
    [[ -z $UI ]] || return 0
    if (( YES )) || ! has_terminal; then
        UI=en; [[ ${LANG:-} != ru* ]] || UI=ru
        return
    fi
    printf 'Language / Язык: 1 — English, 2 — Русский [1]: ' >/dev/tty
    IFS= read -r REPLY </dev/tty || REPLY=''
    UI=en; [[ $REPLY != 2 ]] || UI=ru
}

check_system() {
    local id version memory space folder other
    # shellcheck source=/dev/null
    id=$(. /etc/os-release && echo "$ID") version=$(. /etc/os-release && echo "${VERSION_ID:-0}")
    case $id in
        ubuntu) newer "$version" 22.04 || id='' ;;
        debian) newer "$version" 12 || id='' ;;
        *) id='' ;;
    esac
    [[ -n $id ]] || die 'Нужна Ubuntu 22.04 или новее либо Debian 12 или новее.' 'Ubuntu 22.04 or newer, or Debian 12 or newer is needed.'
    [[ $(uname -m) == x86_64 ]] || die 'Нужен процессор x86_64: для других Quake Live не выпускают.' 'An x86_64 processor is needed, Quake Live is not made for others.'
    [[ -d /run/systemd/system ]] || die 'Нужна система с systemd.' 'A system with systemd is needed.'
    other=$(systemd-detect-virt --container 2>/dev/null || true)
    [[ ${other:-none} == none ]] || die "Это контейнер ($other), а нужна виртуальная машина (KVM) или свой сервер." "This is a container ($other), a virtual machine (KVM) or a real host is needed."

    # Another copy of the project would fight for the same ports and the same service.
    if [[ -f /etc/systemd/system/qlds-control.service ]]; then
        folder=$(sed -n 's/^WorkingDirectory=//p' /etc/systemd/system/qlds-control.service)
        [[ $folder == "$DIR" ]] || die "Проект уже установлен вручную в $folder. Обновляйте его по README, установщик работает только с $DIR." "The project is already installed by hand in $folder. Update it as the README says, this script handles only $DIR."
    fi
    if have docker; then
        folder=$(docker ps -a --filter label=com.docker.compose.project=qlds --format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | sort -u | grep -vxF "$DIR" | head -n 1 || true)
        [[ -z $folder ]] || die "Серверы Quake Live уже запущены из $folder. Установщик их не переносит." "Quake Live servers already run from $folder. This script does not move them."
        # The database of players has the same name in every copy, and --uninstall may delete it.
        if [[ ! -e $DIR ]] && docker volume inspect qlds_redis >/dev/null 2>&1; then
            die 'В Docker остались данные другой копии проекта (том qlds_redis: баны и права игроков). Если они не нужны, удалите том: sudo docker volume rm qlds_redis' 'Docker still holds data of another copy of the project (the volume qlds_redis: bans and permissions). If you do not need them, delete it: sudo docker volume rm qlds_redis'
        fi
    fi
    [[ ! -e $DIR || -d $DIR/.git ]] || die "Папка $DIR занята чем-то другим." "The folder $DIR holds something else."

    memory=$(awk '/^MemTotal:/{print int($2 / 1024)}' /proc/meminfo)
    (( memory >= 700 )) || die "Памяти $memory МБ, нужен хотя бы 1 ГБ." "There are $memory MB of memory, at least 1 GB is needed."
    (( memory >= 1500 )) || warn "Памяти $memory МБ: хватит на один игровой сервер." "There are $memory MB of memory: enough for one game server."
    space=$(df -Pm /var | awk 'NR == 2 {print $4}')
    if have docker && [[ -n $(docker image ls -q ghcr.io/fan4metal/qlds 2>/dev/null) ]]; then
        # The second run of an installation has most of it already.
        [[ -d $DIR/.git ]] || (( space >= 1500 )) || die "На диске свободно $space МБ, нужно 1,5 ГБ." "There are $space MB free on the disk, 1.5 GB are needed."
        (( space >= 300 )) || die "На диске свободно всего $space МБ." "There are only $space MB free on the disk."
    else
        (( space >= 5000 )) || die "На диске свободно $space МБ, нужно 5 ГБ: только образ игры занимает 2,3 ГБ." "There are $space MB free on the disk, 5 GB are needed: the image of the game alone takes 2.3 GB."
    fi
    if ! panel_answers && [[ -n $(ss -Hltn "sport = :$PANEL" 2>/dev/null) ]]; then
        die "Порт $PANEL занят другой программой, он нужен панели." "Port $PANEL is used by another program, the panel needs it."
    fi
}

ask_questions() {
    local ask=1
    if (( YES )) || ! has_terminal; then ask=0; fi
    if [[ -f $DIR/access.txt ]]; then
        OWNER=''
    elif [[ -z $OWNER ]]; then
        (( ask )) || die 'Укажите владельца: --owner и ваш SteamID64.' 'Name the owner: --owner and your SteamID64.'
        printf '\n'
        say 'Ваш SteamID64 — 17 цифр, начинается с 7656119. Найти: https://steamid.io' 'Your SteamID64 has 17 digits and begins with 7656119. Find it at https://steamid.io'
        say 'С ним вы станете администратором своих серверов.' 'It makes you the admin of your servers.'
        while :; do
            question 'SteamID64:' 'SteamID64:'
            OWNER=${REPLY//[[:space:]]/}
            [[ ! $OWNER =~ ^7656119[0-9]{10}$ ]] || break
            say 'Это не SteamID64.' 'That is no SteamID64.'
        done
    fi
    if [[ -z $FILTER ]]; then
        FILTER=1
        if (( ask )); then
            printf '\n'
            say 'Фильтр XDP считает входящий трафик и банит источники флуда. Его видно в панели.' 'The XDP filter counts incoming traffic and bans the sources of a flood. The panel shows it.'
            agree 'Установить фильтр?' 'Install the filter?' 1 || FILTER=0
        fi
    fi
    if [[ -z $GEOBLOCK ]]; then
        GEOBLOCK=0
        if (( ask )); then
            printf '\n'
            say 'Геоблок закрывает игровые порты для всех стран, кроме Европы и России.' 'The geo-block closes the game ports to all countries but Europe, Russia included.'
            ! agree 'Включить геоблок?' 'Turn the geo-block on?' 0 || GEOBLOCK=1
        fi
    fi
    if (( ask )); then
        printf '\n'
        say "Панель и серверы будут в $DIR. Загрузка займёт 5–20 минут." "The panel and the servers go to $DIR. The downloads take 5 to 20 minutes."
        agree 'Начать установку?' 'Start the installation?' 1 || exit 0
    fi
}

install_docker() {
    local compose packages extra
    if have docker; then
        compose=$(docker compose version --short 2>/dev/null || true)
        if newer "${compose#v}" 2.20; then
            run systemctl enable --now docker
            return
        fi
        # Whatever package fits the Docker that is here.
        for packages in docker-compose-plugin docker-compose-v2 docker-compose; do
            newer "$(candidate "$packages")" 2.20 || continue
            run guarded apt_get install -y "$packages"
            return
        done
        die 'Docker уже есть, но Docker Compose старше 2.20. Обновите его: https://docs.docker.com/engine/install/' 'Docker is here, but Docker Compose is older than 2.20. Update it: https://docs.docker.com/engine/install/'
    fi
    # The packages of the system need no foreign repository. Those of Debian 12 are too old.
    compose=''
    for packages in docker-compose-v2 docker-compose; do
        if newer "$(candidate "$packages")" 2.20; then compose=$packages; break; fi
    done
    if [[ -n $compose ]]; then
        packages="docker.io $compose"
        for extra in docker-cli docker-buildx; do [[ -z $(candidate "$extra") ]] || packages+=" $extra"; done
    else
        fetch add_docker_repository
        packages='docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin'
    fi
    # shellcheck disable=SC2086
    run guarded apt_get install -y $packages
    run systemctl enable --now docker
}
add_docker_repository() {
    local id codename
    # shellcheck source=/dev/null
    id=$(. /etc/os-release && echo "$ID") codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/$id/gpg" -o /etc/apt/keyrings/docker.asc || return 1
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$id $codename stable" >/etc/apt/sources.list.d/docker.list
    apt_get update
}

put_files() {
    if [[ ! -d $DIR/.git ]]; then
        fetch git clone --branch "$REF" "$REPO" "$DIR"
    fi
    if [[ ! -f $DIR/.env ]]; then
        cat >"$DIR/.env" <<'EOF'
# Settings of this host for Docker Compose, written by install.sh. All of them: .env.example
# and monitor/README.md. An update does not touch this file.
MONITORING=1
COMPOSE_FILE=compose.yml:instances/compose.json
COMPOSE_PROFILES=instances
EOF
    fi
    if [[ ! -f $DIR/access.txt ]]; then
        { grep '^#' "$DIR/access.txt.example"; printf '%s|admin\n' "$OWNER"; } >"$DIR/access.txt"
    fi
    # The password of the panel, unless there is one.
    run bash "$DIR/monitor/setup.sh"
}

download() {
    local image
    image=$(game_image)
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        say '    Образ игры, 2,3 ГБ' '    The image of the game, 2.3 GB'
        fetch guarded docker pull "$image"
    fi
    fetch in_project guarded env COMPOSE_FILE=compose.yml docker compose pull redis
    say '    Панель' '    The panel'
    # .env names a second file that is there only after the control service has run.
    fetch in_project guarded env COMPOSE_FILE=compose.yml docker compose build monitor
    maps_missing || return 0
    say '    Карты из Steam Workshop' '    Maps of the Steam Workshop'
    # Next to a running game steamcmd can take the last memory of a small host.
    if (( $(awk '/^MemAvailable:/{print int($2 / 1024)}' /proc/meminfo) < 250 )); then
        note 'Для загрузки карт мало свободной памяти. Остановите в панели один из серверов и повторите.' 'There is not enough free memory to download the maps. Stop one of the servers in the panel and try again.'
        return 0
    fi
    # This container stays: steamcmd updates itself in it, and the first server starts sooner.
    if ! run in_project guarded env COMPOSE_FILE=compose.yml docker compose up --no-deps --exit-code-from workshop workshop; then
        note 'Карты Workshop не загрузились. Их ещё раз загрузит первый запуск сервера.' 'The Workshop maps did not load. The first start of a server tries again.'
    fi
}
maps_missing() {
    local folder item _
    folder=$(docker volume inspect -f '{{.Mountpoint}}' qlds_steamapps 2>/dev/null) || return 0
    while read -r item _; do
        [[ ! $item =~ ^[0-9]+$ || -d $folder/workshop/content/282440/$item ]] || return 0
    done <"$DIR/workshop.txt"
    return 1
}
in_project() { (cd "$DIR" && "$@"); }

panel_answers() {
    [[ -f $DIR/monitor-local/password ]] || return 1
    # The password goes by a file: arguments are visible to everybody on the host.
    curl -fsS --max-time 5 -o /dev/null -K <(printf 'user = "admin:%s"\n' "$(<"$DIR/monitor-local/password")") "http://127.0.0.1:$PANEL/" 2>/dev/null
}
wait_for() { local i; for i in {1..60}; do if "$@"; then return 0; fi; sleep 1; done; echo "Waited for a minute: $*"; return 1; }
control_answers() { [[ -f $DIR/instances/compose.json && -n $(find /run/qlds-control -name servers.json -mmin -1 2>/dev/null) ]]; }

start_panel() {
    run python3 -B "$DIR/control/control.py" install
    run wait_for control_answers
    run compose up -d --no-deps monitor
    run wait_for panel_answers
}

install_geoblock() {
    run guarded apt_get install -y ipset iptables curl
    if ! run guarded bash "$DIR/geoblock/geoblock.sh" install; then
        note "Геоблок не включился. Включите его в панели на вкладке «География»." "The geo-block is not on. Turn it on in the panel, on the tab Geography."
        return
    fi
    GEOBLOCK=panel
    save_state
}

# Whether this SSH session, or without one the way out, still works.
link_works() {
    local client port server='' info='' line try
    read -r client port _ server <<<"$(ssh_connection)"
    for try in {1..15}; do
        # Something for the client to acknowledge.
        printf '.'
        sleep 2
        if [[ -n $client ]]; then
            info=$(ss -Htni state established "dst [${client}] and dport = :$port" 2>/dev/null || true)
            # Somebody has confirmed something since the filter came. Any client of sshd will do:
            # the driver would lose them all, and this session may be an old one that broke before.
            while IFS= read -r line; do
                if [[ $line != *unacked:* && $line =~ lastack:([0-9]+) ]] && (( BASH_REMATCH[1] < try * 2000 )); then
                    printf '\n'
                    return 0
                fi
            done < <(ss -HtniO state established "sport = :${server:-22}" 2>/dev/null || true)
            [[ -n $info ]] || client=''
        elif curl -fsS --max-time 10 -o /dev/null https://github.com 2>>"$LOG"; then
            printf '\n'
            return 0
        fi
    done
    printf '\n'
    # Nothing was sent to the client, so it could not confirm anything.
    [[ -n $info && $info != *unacked:* ]] && curl -fsS --max-time 10 -o /dev/null https://github.com 2>>"$LOG"
}

no_filter() {
    note "Фильтр не установлен: $1 Панель работает и без него." "The filter is not installed: $2 The panel works without it."
    FILTER=0
    save_state
}
filter_reports() { [[ -n $(find /run/xdp-rate-monitor -name "$IFACE.json" -newermt '-15 seconds' 2>/dev/null) ]]; }
drop_filter() { systemctl disable --now "$(filter_unit)" >>"$LOG" 2>&1 || true; }

install_filter() {
    local client
    [[ -n $IFACE ]] || IFACE=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1)
    if [[ -z $IFACE ]]; then no_filter 'не найден сетевой интерфейс.' 'no network interface found.'; return; fi
    if ! newer "$(candidate libbpf-dev)" 0.8; then
        no_filter 'в этой системе слишком старая библиотека libbpf, нужна Ubuntu 24.04 или Debian 12.' 'the libbpf of this system is too old, Ubuntu 24.04 or Debian 12 is needed.'; return
    fi
    if ! systemctl is-active --quiet "$(filter_unit)" && [[ $(ip -d link show dev "$IFACE") == *prog/xdp* ]]; then
        no_filter "на $IFACE уже работает другая программа XDP." "another XDP program already works on $IFACE."; return
    fi
    save_state
    # New versions come with --update.
    if systemctl is-active --quiet "$(filter_unit)" && filter_reports; then
        say '    Уже работает' '    Works already'
        return
    fi
    if ! run guarded apt_get install -y clang llvm gcc make libbpf-dev libelf-dev zlib1g-dev iproute2 procps; then
        no_filter 'не установились пакеты для сборки.' 'the packages to build it did not install.'; return
    fi
    [[ -d $FILTER_DIR/.git ]] || fetch guarded git clone --branch "$FILTER_REF" "$FILTER_REPO" "$FILTER_DIR"
    client=$(ssh_connection); client=${client%% *}
    if [[ ! -f /etc/xdp-rate-limit/config.json ]]; then
        run write_filter_settings "$client"
    fi
    build_filter
}
# What the panel needs, and the limit on the size of packets for the game ports.
write_filter_settings() {
    mkdir -p /etc/xdp-rate-limit
    python3 -I - "$FILTER_DIR/etc/config.json" /etc/xdp-rate-limit/config.json "$1" <<'EOF'
import ipaddress, json, sys
source, target, client = sys.argv[1:]
settings = json.load(open(source, encoding="utf-8"))
settings.update(monitor_gid=1000, monitor_unban=True, monitor_config=True, udp_max_payload=800)
try:
    client = str(ipaddress.IPv4Address(client.removeprefix("::ffff:")))
    if client not in settings["whitelist"]:
        settings["whitelist"].append(client)
except ValueError:
    pass
with open(target, "x", encoding="utf-8") as file:
    json.dump(settings, file, indent=2)
EOF
    chmod 600 /etc/xdp-rate-limit/config.json
}
# A driver may drop the connection when a program is attached. The timer takes the filter off
# again if this script does not live to say that all is well.
build_filter() {
    systemctl stop "$ROLLBACK.timer" 2>/dev/null || true
    run systemd-run --collect --unit="$ROLLBACK" --on-active=600 systemctl disable --now "$(filter_unit)"
    if ! run build_filter_files; then
        drop_filter
        systemctl stop "$ROLLBACK.timer" 2>/dev/null || true
        no_filter "сборка или запуск не удались, подробности в $LOG." "it did not build or start, see $LOG."
        return
    fi
    say '    Проверяю, что связь с сервером не пропала' '    Checking that the connection still works'
    if ! link_works; then
        drop_filter
        systemctl stop "$ROLLBACK.timer" 2>/dev/null || true
        no_filter "с ним пропадает связь по $IFACE, он снова выключен." "the connection by $IFACE breaks with it, it is off again."
        return
    fi
    systemctl stop "$ROLLBACK.timer" 2>/dev/null || true
    run wait_for filter_reports || note "Фильтр работает, но панель не получает его данные. Проверьте monitor_gid в /etc/xdp-rate-limit/config.json" "The filter works, but the panel does not get its data. Check monitor_gid in /etc/xdp-rate-limit/config.json"
}
build_filter_files() { (cd "$FILTER_DIR" && SSH_CONNECTION=$(ssh_connection) bash install.sh "$IFACE"); }

show_info() {
    local client server port address user panel_port=$PANEL flag='' forwarding
    read -r client _ server port <<<"$(ssh_connection)" || true
    user=${SUDO_USER:-root}
    address=${server#::ffff:}
    if [[ -z $address ]] || private_address "$address"; then address=$(t 'АДРЕС_СЕРВЕРА' 'SERVER_ADDRESS'); fi
    [[ ${port:-22} == 22 ]] || flag="-p $port "
    printf '\n'
    say '1. На своём компьютере откройте терминал (в Windows — PowerShell) и выполните:' '1. On your own computer open a terminal (PowerShell on Windows) and run:'
    printf '\n     ssh -N %s-L %s:127.0.0.1:%s %s@%s\n\n' "$flag" "$panel_port" "$PANEL" "$user" "$address"
    say "   Если вы обычно входите по имени из ~/.ssh/config или с ключом (-i), подключайтесь так же, добавив -N -L $panel_port:127.0.0.1:$PANEL" "   If you usually connect by a name of ~/.ssh/config or with a key (-i), do the same here and add -N -L $panel_port:127.0.0.1:$PANEL"
    say '   Команда ничего не выводит. Не закрывайте окно, пока смотрите панель.' '   It prints nothing. Keep the window open while you use the panel.'
    printf '\n'
    say "2. Откройте в браузере: http://127.0.0.1:$panel_port" "2. Open in the browser: http://127.0.0.1:$panel_port"
    printf '\n     %s admin\n     %s %s\n\n' "$(t 'Логин: ' 'Login:   ')" "$(t 'Пароль:' 'Password:')" "$(cat "$DIR/monitor-local/password" 2>/dev/null || echo '?')"
    say '3. Нажмите «Создать сервер».' '3. Press "Create a server".'
    printf '\n'
    say "Если порт $PANEL занят на вашем компьютере: -L 8788:127.0.0.1:$PANEL и http://127.0.0.1:8788" "If port $PANEL is in use on your computer: -L 8788:127.0.0.1:$PANEL and http://127.0.0.1:8788"
    say 'Если у хостера есть свой файрвол, откройте в нём порты 27960–27975, UDP и TCP.' 'If your hoster has a firewall of its own, open the ports 27960-27975 there, UDP and TCP.'
    forwarding=$(sshd -T 2>/dev/null | awk '$1 == "allowtcpforwarding" {print $2}' || true)
    case ${forwarding:-yes} in
        yes|all|local) ;;
        *) warn 'В /etc/ssh/sshd_config запрещены туннели (AllowTcpForwarding). Без них панель не открыть.' 'Tunnels are forbidden in /etc/ssh/sshd_config (AllowTcpForwarding). The panel does not open without them.' ;;
    esac
    printf '\n'
    say "Показать это снова: sudo bash $DIR/install.sh --info" "To see this again: sudo bash $DIR/install.sh --info"
    say "Обновить: --update     Удалить: --uninstall" "To update: --update     To remove: --uninstall"
}

finish() {
    local item
    printf '\n----------------------------------------------------------------------\n'
    if (( FILTER )); then say 'Готово. Панель работает, фильтр включён.' 'Done. The panel works, the filter is on.'
    else say 'Готово. Панель работает.' 'Done. The panel works.'; fi
    for item in "${NOTES[@]}"; do printf '  ! %s\n' "$item"; done
}

# --- What the script can do ------------------------------------------------------------------

install_all() {
    TOTAL=5
    check_system
    ask_questions
    TOTAL=$((4 + GEOBLOCK + FILTER))
    save_state
    step 'Пакеты и Docker' 'Packages and Docker'
    run guarded apt_get update
    run guarded apt_get install -y ca-certificates curl git python3 iproute2
    install_docker
    run wait_for docker info
    step 'Файлы проекта' 'Files of the project'
    put_files
    step 'Загрузка образов и карт' 'Images and maps'
    download
    step 'Служба управления и панель' 'The control service and the panel'
    start_panel
    # Both after the downloads, which the filter would take for a flood.
    if (( GEOBLOCK )); then step 'Геоблок' 'The geo-block'; install_geoblock; fi
    if (( FILTER )); then step 'Фильтр XDP' 'The XDP filter'; install_filter; fi
    finish
    show_info
}

# The button of the panel. What is a note during the installation of the whole is an error here.
add_filter() {
    installed
    TOTAL=1 FILTER=1
    step 'Фильтр XDP' 'The XDP filter'
    run guarded apt_get update
    install_filter
    (( FILTER )) || die "${NOTES[-1]}" "${NOTES[-1]}"
    save_state
    finish
}

installed() { [[ -d $DIR/.git && -f $DIR/.env ]] || die "В $DIR ничего не установлено." "Nothing is installed in $DIR."; }

update() {
    installed
    TOTAL=$((3 + (${FILTER:-0} ? 1 : 0)))
    step 'Новая версия' 'The new version'
    fetch guarded git -C "$DIR" fetch origin "$REF"
    # Only what needs no decision, so nothing of the owner gets lost.
    if ! run git -C "$DIR" merge --ff-only FETCH_HEAD; then
        git -C "$DIR" status --short | sed 's/^/    /'
        die "Файлы проекта в $DIR изменены и мешают обновлению. Свои настройки храните в .env, instances/ и geoblock/allow.txt. Журнал: $LOG" "Files of the project in $DIR were changed and are in the way. Keep your settings in .env, instances/ and geoblock/allow.txt. The log: $LOG"
    fi
    # The rest is done by the new version of this script.
    exec bash "$DIR/install.sh" --update-continue
}
update_continue() {
    local before
    installed
    TOTAL=$((3 + (${FILTER:-0} ? 1 : 0))) STEPS=1
    step 'Загрузка образов и карт' 'Images and maps'
    download
    step 'Служба управления и панель' 'The control service and the panel'
    start_panel
    if (( ${FILTER:-0} )) && [[ -d $FILTER_DIR/.git ]]; then
        step 'Фильтр XDP' 'The XDP filter'
        before=$(git -C "$FILTER_DIR" rev-parse HEAD)
        fetch guarded git -C "$FILTER_DIR" fetch origin "$FILTER_REF"
        if ! run git -C "$FILTER_DIR" merge --ff-only FETCH_HEAD; then
            note "Файлы в $FILTER_DIR изменены, фильтр остался прежним." "Files in $FILTER_DIR were changed, the filter stays as it is."
        elif [[ $before != "$(git -C "$FILTER_DIR" rev-parse HEAD)" ]]; then
            build_filter
        fi
    fi
    finish
    say 'Игровые серверы не перезапускались. Если в карточке сервера сказано о новых настройках, перезапустите его в панели, когда там никто не играет.' 'The game servers were not restarted. If a card tells of new settings, restart that server in the panel when nobody plays there.'
}

uninstall() {
    local wipe=0 unit
    [[ -d $DIR ]] || die "В $DIR ничего не установлено." "Nothing is installed in $DIR."
    if (( ! YES )); then
        has_terminal || die 'Добавьте --yes, чтобы удалить без вопросов. Данные останутся.' 'Add --yes to remove it without questions. The data stays.'
        agree 'Остановить и убрать все серверы, панель и фильтр?' 'Stop and remove all the servers, the panel and the filter?' 0 || exit 0
        ! agree "Удалить и данные: настройки серверов, историю панели, баны и права игроков? Вернуть их будет нельзя." "Delete the data too: settings of the servers, history of the panel, bans and permissions? There is no way back." 0 || wipe=1
    fi
    TOTAL=1
    step 'Удаление' 'Removing'
    [[ ! -f /etc/systemd/system/qlds-control.service ]] || run python3 -B "$DIR/control/control.py" uninstall
    # A geo-block set up from another copy of the project is not ours.
    if grep -qsF "$DIR/" /etc/systemd/system/qlds-geoblock.service; then
        run bash "$DIR/geoblock/geoblock.sh" uninstall
        # Another installation brings it back.
        GEOBLOCK=1
        save_state
    fi
    if [[ -d $FILTER_DIR/.git ]]; then
        for unit in /etc/systemd/system/multi-user.target.wants/xdp-rate-limit@*.service; do
            [[ ! -L $unit ]] || run systemctl disable --now "${unit##*/}"
        done
        rm -rf /usr/local/lib/xdp-rate-limit /etc/systemd/system/xdp-rate-limit@.service \
            /usr/local/sbin/{xdp-rate-loader,xdp-rate-daemon,xdp-bans,xdp-rate-limit-wrapper}
        systemctl daemon-reload
    fi
    if have docker; then
        if (( wipe )); then run compose --profile '*' down --volumes; else run compose --profile '*' down; fi
    fi
    if (( wipe )); then
        docker image rm "$(game_image)" qlds-monitor steamcmd/steamcmd redis:7-alpine >>"$LOG" 2>&1 || true
        rm -rf "$DIR" "$FILTER_DIR" /etc/xdp-rate-limit /var/lib/qlds-geoblock "$STATE"
        say 'Удалено вместе с данными. Docker остался.' 'Removed with the data. Docker stays.'
    else
        say "Удалено. Настройки остались в $DIR, история и баны — в томах Docker. Вернуть всё: sudo bash $DIR/install.sh" "Removed. The settings stay in $DIR, history and bans in the volumes of Docker. To bring it all back: sudo bash $DIR/install.sh"
    fi
}

usage() {
    say 'Использование: sudo bash install.sh [--update | --add-filter | --uninstall | --info]' 'Usage: sudo bash install.sh [--update | --add-filter | --uninstall | --info]'
    cat <<'EOF'
  --owner STEAMID64            the admin of the servers
  --filter | --no-filter       the XDP filter, on by default
  --geoblock | --no-geoblock   only Europe can connect, off by default
  --lang en|ru
  --yes                        no questions
EOF
}

main() {
    while (( $# )); do
        case $1 in
            --owner) OWNER=${2:-}; shift; [[ $OWNER =~ ^7656119[0-9]{10}$ ]] || die 'После --owner нужен SteamID64: 17 цифр, начинается с 7656119.' '--owner needs a SteamID64: 17 digits, the first ones are 7656119.' ;;
            --lang) UI=${2:-}; shift; [[ $UI == ru || $UI == en ]] || { UI=en; die '' '--lang is ru or en.'; } ;;
            --filter) FILTER=1 ;;
            --no-filter) FILTER=0 ;;
            --geoblock) GEOBLOCK=1 ;;
            --no-geoblock) GEOBLOCK=0 ;;
            --yes|-y) YES=1 ;;
            --update|--uninstall|--info|--add-filter|--update-continue) ACTION=${1#--} ;;
            --help|-h) usage; exit ;;
            *) usage >&2; exit 2 ;;
        esac
        shift || break
    done
    (( EUID == 0 )) || die 'Запустите через sudo: sudo bash install.sh' 'Run it with sudo: sudo bash install.sh'
    load_state
    choose_language
    if [[ $ACTION == info ]]; then installed; show_info; return; fi
    # Two at once would spoil each other's work. exec keeps the lock for the second half of an update.
    if [[ -z ${QLDS_LOCKED:-} ]]; then
        exec 9>/run/qlds-install.lock
        flock -n 9 || die 'Установщик уже работает в другом окне.' 'The installer already runs in another window.'
        export QLDS_LOCKED=1
    fi
    touch "$LOG"; chmod 600 "$LOG"
    printf '\n##### %s %s\n' "$(date -Is)" "$ACTION" >>"$LOG"
    STEP=$(t 'Проверка системы' 'Checking the system')
    trap 'fail $?' ERR
    trap interrupted INT TERM
    case $ACTION in
        install) install_all ;;
        update) update ;;
        update-continue) update_continue ;;
        add-filter) add_filter ;;
        uninstall) uninstall ;;
    esac
}

# Read as a whole before it starts: an update replaces this file.
main "$@"; exit
