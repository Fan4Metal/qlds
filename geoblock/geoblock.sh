#!/usr/bin/env bash
# Host firewall for the game servers: drop traffic to their published ports
# from every address outside the allowed countries (Europe by default).
#
# Docker publishes ports by DNAT, so that traffic passes the FORWARD chain, not
# INPUT — ufw and plain INPUT rules never see it. The rules therefore live in
# Docker's DOCKER-USER chain, which it keeps first in FORWARD and never flushes.
# IPv6 connections to a container without IPv6 go through docker-proxy on the
# host instead, so for IPv6 the same rules are hooked into INPUT as well.
#
# Only connections *to* the ports in GEOBLOCK_PORTS are checked (conntrack
# original direction and original destination port), so the servers' own
# outbound traffic — Steam master server, Workshop, qlstats — is not affected.
#
# Allowed addresses form one ipset per address family:
#   - the country lists of GEOBLOCK_COUNTRIES from ipdeny.com or ipverse, cached in
#     /var/lib/qlds-geoblock so a reboot works without network;
#   - private networks (LAN, Tailscale/CGNAT 100.64.0.0/10, IPv6 ULA);
#   - the hosts of GEOBLOCK_ALLOW_HOSTS (qlstats.net), resolved on each apply;
#   - entries of the git-ignored allow.txt next to this script.
# Sets are rebuilt aside and swapped in, so a failed download or a bad entry
# leaves the previous rules in place.
#
# Settings: geoblock.conf next to this script, then the git-ignored panel.conf with
# what was chosen in the monitoring panel. It is written by control/geoblock.py.
#
# Usage (as root; needs ipset, iptables, curl):
#   bash geoblock/geoblock.sh apply      # load from cache (download what's missing) and set up the rules
#   bash geoblock/geoblock.sh update     # download fresh lists, then apply
#   bash geoblock/geoblock.sh remove     # take the rules and sets away
#   bash geoblock/geoblock.sh status     # sets, rules with drop counters, timer
#   bash geoblock/geoblock.sh install    # systemd units: apply at boot / Docker start, weekly update
#   bash geoblock/geoblock.sh uninstall  # remove the units and the rules
set -euo pipefail

SCRIPT="$(readlink -f "$0")"
DIR="$(dirname "$SCRIPT")"
CONF="$DIR/geoblock.conf"
PANEL_CONF="$DIR/panel.conf"
ALLOW_FILE="$DIR/allow.txt"

CACHE_DIR=/var/lib/qlds-geoblock
CHAIN=QLDS-GEO
SET4=qlds-geo4
SET6=qlds-geo6
SAMPLES=qlds-udp-sample
# Fewer IPv4 networks than this while lists are missing mean that the download went
# wrong: refuse to apply them rather than shut nearly everybody out.
MIN_V4_ENTRIES=1000

UNIT=qlds-geoblock
UPDATE_UNIT=qlds-geoblock-update
SAMPLE_UNIT=qlds-geoblock-sample
UNIT_DIR=/etc/systemd/system

PRIVATE4=(10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16)
PRIVATE6=(::1/128 fc00::/7 fe80::/10)

# On a terminal, downloads show a progress line that log/warn clear first; the
# systemd journal gets only the summaries.
TTY=0
[[ -t 1 ]] && TTY=1
clear_line() { if (( TTY )); then printf '\r\033[K'; fi; }

log()  { clear_line; echo ">>> $*"; }
warn() { clear_line; echo "WARNING: $*" >&2; }
die()  { echo "ERROR: $*" >&2; exit 1; }

[[ -r $CONF ]] || die "settings file not found: $CONF"
# shellcheck source=/dev/null
source "$CONF"
if [[ -r $PANEL_CONF ]]; then
    # shellcheck source=/dev/null
    source "$PANEL_CONF"
fi
: "${GEOBLOCK_COUNTRIES:?is empty in geoblock.conf}"
: "${GEOBLOCK_PORTS:?is empty in geoblock.conf}"
GEOBLOCK_ALLOW_HOSTS="${GEOBLOCK_ALLOW_HOSTS:-}"
GEOBLOCK_IPV6="${GEOBLOCK_IPV6:-1}"
GEOBLOCK_SAMPLE="${GEOBLOCK_SAMPLE:-0}"
GEOBLOCK_SAMPLE_GID="${GEOBLOCK_SAMPLE_GID:-1000}"

need_root() {
    [[ $EUID -eq 0 ]] || die "run as root: sudo bash geoblock/geoblock.sh $*"
}

need_cmds() {
    local c
    for c in "$@"; do
        command -v "$c" >/dev/null || die "'$c' is not installed (Debian/Ubuntu: apt install ipset iptables curl)"
    done
}

# Whether IPv6 is filtered: enabled in the settings and possible on this host.
ipv6_on() {
    [[ $GEOBLOCK_IPV6 == 1 ]] && [[ -e /proc/net/if_inet6 ]] && command -v ip6tables >/dev/null
}

# Where the lists come from, the one that worked last goes first. Some networks let through
# only the first 15 KB from ipdeny.com and then nothing, hence the copy at another host.
SOURCES=(ipdeny ipverse)
zone_url() { # source family country
    case $1$2 in
        ipdeny4) echo "https://www.ipdeny.com/ipblocks/data/aggregated/$3-aggregated.zone" ;;
        ipdeny6) echo "https://www.ipdeny.com/ipv6/ipaddresses/aggregated/$3-aggregated.zone" ;;
        ipverse*) echo "https://raw.githubusercontent.com/ipverse/country-ip-blocks/master/country/$3/ipv$2-aggregated.txt" ;;
    esac
}

# Download one country list into the cache. A file that is not a plain list of
# networks (an error page, say) is rejected and the cached copy kept. A country that
# has no list at any source gets an empty file, so that it is not asked for each time.
fetch_zone() { # family country [cached]
    local dir="$CACHE_DIR/v$1" tmp err errors='' attempt source absent=1
    mkdir -p "$dir"
    tmp="$(mktemp "$dir/.$2.XXXXXX")"
    for source in "${SOURCES[@]}"; do
        # Own retry loop: curl's --retry skips errors such as the HTTP/2 stream
        # resets ipdeny.com produces now and then, hence also --http1.1.
        for attempt in 1 2 3; do
            if err="$(curl -fsS --http1.1 --compressed --connect-timeout 15 --speed-limit 500 --speed-time 8 --max-time 60 \
                -o "$tmp" "$(zone_url "$source" "$1" "$2")" 2>&1)"; then
                sed -i '/^#/d' "$tmp"
                if [[ -s $tmp ]] && ! grep -qvE '^[0-9a-fA-F:.]+/[0-9]+$' "$tmp"; then
                    mv "$tmp" "$dir/$2.zone"
                    if [[ $source != "${SOURCES[0]}" && $errors != *"error: 404"* ]]; then SOURCES=("$source" "${SOURCES[0]}"); fi
                    return 0
                fi
                err="not a list of networks"
            fi
            [[ $err == *"error: 404"* ]] || absent=0
            # No such list, or a connection that stalls: the next attempt would not help.
            [[ $err == *"error: 404"* || $err == *"(28)"* ]] && break
            (( attempt < 3 )) && sleep 2
        done
        errors+="${errors:+; }$source: ${err#curl: }"
    done
    if (( absent )) && [[ ! -s $dir/$2.zone ]]; then
        : >"$tmp"
        mv "$tmp" "$dir/$2.zone"
        return 0
    fi
    rm -f "$tmp"
    warn "could not download the IPv$1 list of '$2'${3:+ (keeping the cached one)}: $errors"
    return 1
}

download() { # family [missing-only]
    local cc todo=() n=0 ok=0 failed=0
    for cc in $GEOBLOCK_COUNTRIES; do
        if [[ ${2:-} == missing-only && -e $CACHE_DIR/v$1/$cc.zone ]]; then
            continue
        fi
        todo+=("$cc")
    done
    (( ${#todo[@]} )) || return 0

    for cc in "${todo[@]}"; do
        if (( TTY )); then
            printf '\r\033[K    IPv%s lists: %d/%d, downloading %s...' "$1" "$n" "${#todo[@]}" "$cc"
        fi
        if fetch_zone "$1" "$cc" "$([[ -s $CACHE_DIR/v$1/$cc.zone ]] && echo cached)"; then
            (( ++ok ))
            failed=0
        elif (( ++failed >= 3 )); then
            # Network or both sources down: don't spend minutes on every country.
            warn "three downloads failed in a row, giving up on the IPv$1 lists for now"
            break
        fi
        (( ++n ))
    done
    log "IPv$1 lists: $ok of ${#todo[@]} downloaded"
}

# Print the country networks of one family from the cache.
country_entries() { # family
    local cc file
    for cc in $GEOBLOCK_COUNTRIES; do
        file="$CACHE_DIR/v$1/$cc.zone"
        if [[ -s $file ]]; then
            cat "$file"
        elif [[ ! -e $file || $1 == 4 ]]; then
            warn "no IPv$1 list for '$cc', its addresses stay blocked"
        fi
    done
}

# Print the always-allowed entries of one family.
extra_entries() { # family
    local host addrs
    if [[ $1 == 4 ]]; then printf '%s\n' "${PRIVATE4[@]}"; else printf '%s\n' "${PRIVATE6[@]}"; fi

    for host in $GEOBLOCK_ALLOW_HOSTS; do
        # ahostsv6 also returns IPv4-mapped ::ffff:a.b.c.d for hosts without AAAA.
        addrs="$(getent "ahostsv$1" "$host" | awk '{print $1}' | grep -v '^::ffff:' | sort -u || true)"
        if [[ -n $addrs ]]; then
            echo "$addrs"
        elif [[ $1 == 4 ]]; then
            warn "could not resolve $host"
        fi
    done

    if [[ -r $ALLOW_FILE ]]; then
        sed -e 's/#.*//' -e 's/[[:space:]]//g' "$ALLOW_FILE" | grep -v '^$' |
            if [[ $1 == 4 ]]; then grep -v ':' || true; else grep ':' || true; fi
    fi
}

# Build the set aside and swap it in, so the live set is never half-filled.
load_set() { # family set entries-file
    local family=inet new="$2-new"
    [[ $1 == 6 ]] && family=inet6
    ipset destroy "$new" 2>/dev/null || true
    { echo "create $new hash:net family $family hashsize 16384 maxelem 1048576"
      sed "s/^/add $new /" "$3"; } | ipset -exist restore \
        || { ipset destroy "$new" 2>/dev/null || true; die "ipset rejected the IPv$1 list (see the line above)"; }
    if ipset list -n "$2" >/dev/null 2>&1; then
        ipset swap "$new" "$2"
        ipset destroy "$new"
    else
        ipset rename "$new" "$2"
    fi
}

hook() { # iptables-command parent-chain
    "$1" -C "$2" -j "$CHAIN" 2>/dev/null || "$1" -I "$2" 1 -j "$CHAIN"
}

set_rules() { # family
    local ipt=iptables set=$SET4 range proto
    [[ $1 == 6 ]] && { ipt=ip6tables; set=$SET6; }
    "$ipt" -N "$CHAIN" 2>/dev/null || "$ipt" -F "$CHAIN"
    for range in $GEOBLOCK_PORTS; do
        for proto in udp tcp; do
            "$ipt" -A "$CHAIN" -p "$proto" -m conntrack --ctdir ORIGINAL --ctorigdstport "$range" \
                -m set ! --match-set "$set" src -j DROP
        done
    done
    if [[ $1 == 4 ]]; then
        hook iptables DOCKER-USER
        # Optional bounded sample of IPv4 sources denied on game UDP ports.
        # Install only AFTER all DROP rules. SET continues to the original DROP.
        if [[ $GEOBLOCK_SAMPLE == 1 ]]; then
            ipset create "$SAMPLES" hash:ip family inet timeout 65 maxelem 1024 -exist || {
                warn "Cannot create sample set, keeping the DROP rules."
                return 0
            }
            for range in $GEOBLOCK_PORTS; do
                iptables -I "$CHAIN" 1 -p udp --dport 27960:27975 \
                    -m conntrack --ctdir ORIGINAL --ctorigdstport "$range" \
                    -m set ! --match-set "$set" src \
                    -m limit --limit 4/second --limit-burst 8 \
                    -j SET --add-set "$SAMPLES" src || {
                        warn "Cannot sample $range (xt_SET unavailable?), keeping the DROP rules."
                    }
            done
        else
            ipset destroy "$SAMPLES" 2>/dev/null || true
        fi
    else
        hook ip6tables INPUT                        # IPv6 via docker-proxy
        if ip6tables -n -L DOCKER-USER >/dev/null 2>&1; then
            hook ip6tables DOCKER-USER              # containers with their own IPv6
        fi
    fi
}

remove_family() { # family
    local ipt=iptables set=$SET4 parent
    [[ $1 == 6 ]] && { ipt=ip6tables; set=$SET6; }
    command -v "$ipt" >/dev/null || return 0
    for parent in DOCKER-USER INPUT; do
        while "$ipt" -D "$parent" -j "$CHAIN" 2>/dev/null; do :; done
    done
    "$ipt" -F "$CHAIN" 2>/dev/null && "$ipt" -X "$CHAIN"
    ipset destroy "$set" 2>/dev/null || true
    ipset destroy "$set-new" 2>/dev/null || true
    if [[ $1 == 4 ]]; then ipset destroy "$SAMPLES" 2>/dev/null || true; fi
}

apply_family() { # family
    local set=$SET4 entries count cc missing=0
    [[ $1 == 6 ]] && set=$SET6
    download "$1" missing-only
    entries="$(mktemp)"
    country_entries "$1" >"$entries"
    count="$(wc -l <"$entries")"
    for cc in $GEOBLOCK_COUNTRIES; do
        [[ -s $CACHE_DIR/v$1/$cc.zone ]] || (( ++missing ))
    done
    if [[ $1 == 4 ]] && (( count == 0 || missing && count < MIN_V4_ENTRIES )); then
        rm -f "$entries"
        die "only $count IPv4 networks in the country lists, $missing lists are missing; rules left unchanged"
    fi
    if [[ $1 == 6 && $count -eq 0 ]]; then
        rm -f "$entries"
        warn "no IPv6 country lists, IPv6 rules left unchanged"
        return
    fi
    extra_entries "$1" >>"$entries"
    load_set "$1" "$set" "$entries"
    rm -f "$entries"
    set_rules "$1"
    log "IPv$1: $count country networks allowed on ports $GEOBLOCK_PORTS"
}

cmd_apply() {
    need_root apply
    need_cmds ipset iptables curl getent
    iptables -n -L DOCKER-USER >/dev/null 2>&1 \
        || die "Docker's DOCKER-USER chain is missing — is Docker running?"
    apply_family 4
    if ipv6_on; then
        apply_family 6
    else
        remove_family 6
        log "IPv6: not filtered (disabled in geoblock.conf or not available on this host)"
    fi
}

cmd_update() {
    need_root update
    need_cmds curl
    log "Downloading the country lists..."
    download 4
    if ipv6_on; then download 6; fi
    cmd_apply
}

cmd_remove() {
    need_root remove
    need_cmds ipset iptables
    remove_family 4
    remove_family 6
    log "Geo-blocking rules removed."
}

cmd_status() {
    need_root status
    local ipt set
    for ipt in iptables ip6tables; do
        set=$SET4; [[ $ipt == ip6tables ]] && set=$SET6
        command -v "$ipt" >/dev/null || continue
        echo "=== $ipt"
        if ipset list -n "$set" >/dev/null 2>&1; then
            ipset list -t "$set" | grep -E '^(Name|Number of entries):'
        else
            echo "set $set: not loaded"
        fi
        "$ipt" -n -v -L "$CHAIN" 2>/dev/null || echo "chain $CHAIN: not present"
    done
    if command -v systemctl >/dev/null; then
        echo "=== systemd"
        systemctl is-active "$UNIT.service" || true
        systemctl list-timers --no-pager "$UPDATE_UNIT.timer" "$SAMPLE_UNIT.timer" 2>/dev/null || true
    fi
}

cmd_sample() {
    need_root sample
    [[ $GEOBLOCK_SAMPLE == 1 ]] || return 0
    ipset list -n "$SAMPLES" >/dev/null 2>&1 || return 0
    /bin/bash "$DIR/sample.sh" "$GEOBLOCK_SAMPLE_GID"
}

cmd_install() {
    need_root install
    need_cmds ipset iptables curl getent systemctl

    # First run here, in the foreground, so the downloads show progress; the
    # service started below then loads the cached lists in a moment.
    cmd_apply
    log "Installing the systemd units..."

    cat >"$UNIT_DIR/$UNIT.service" <<EOF
[Unit]
Description=Quake Live servers: drop traffic from outside the allowed countries
Documentation=file://$(dirname "$DIR")/README.md
After=docker.service network-online.target
Wants=network-online.target
# Docker restarted -> rules re-applied.
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash "$SCRIPT" apply
ExecStop=/bin/bash "$SCRIPT" remove

[Install]
WantedBy=docker.service
EOF

    cat >"$UNIT_DIR/$UPDATE_UNIT.service" <<EOF
[Unit]
Description=Quake Live servers: refresh the country address lists
After=network-online.target $UNIT.service
Wants=network-online.target

[Service]
Type=oneshot
# Do nothing while geo-blocking is stopped.
ExecCondition=systemctl is-active --quiet $UNIT.service
ExecStart=/bin/bash "$SCRIPT" update
EOF

    cat >"$UNIT_DIR/$UPDATE_UNIT.timer" <<EOF
[Unit]
Description=Weekly refresh of the Quake Live geo-blocking lists

[Timer]
OnCalendar=weekly
RandomizedDelaySec=6h
Persistent=true

[Install]
WantedBy=timers.target
EOF

    cat >"$UNIT_DIR/$SAMPLE_UNIT.service" <<EOF
[Unit]
Description=Quake Live blocked UDP source sample
After=$UNIT.service

[Service]
Type=oneshot
ExecCondition=systemctl is-active --quiet $UNIT.service
ExecStart=/bin/bash "$SCRIPT" sample
EOF

    cat >"$UNIT_DIR/$SAMPLE_UNIT.timer" <<EOF
[Unit]
Description=Sample Quake Live blocked UDP sources once a minute

[Timer]
OnCalendar=minutely
AccuracySec=1s

[Install]
WantedBy=timers.target
EOF

    systemctl daemon-reload
    systemctl enable "$UNIT.service" "$UPDATE_UNIT.timer"
    systemctl start "$UNIT.service"
    if [[ $GEOBLOCK_SAMPLE == 1 ]]; then
        systemctl enable --now "$SAMPLE_UNIT.timer"
        systemctl start "$SAMPLE_UNIT.service"
        log "Installed: $SAMPLE_UNIT.timer (every minute, GID $GEOBLOCK_SAMPLE_GID)."
    else
        systemctl disable --now "$SAMPLE_UNIT.timer"
    fi
    systemctl start "$UPDATE_UNIT.timer"
    log "Installed: $UNIT.service (active), $UPDATE_UNIT.timer (weekly)."
}

cmd_uninstall() {
    need_root uninstall
    need_cmds systemctl
    systemctl disable --now "$SAMPLE_UNIT.timer" 2>/dev/null || true
    rm -f "$UNIT_DIR/$SAMPLE_UNIT.service" "$UNIT_DIR/$SAMPLE_UNIT.timer"
    systemctl disable --now "$UPDATE_UNIT.timer" "$UNIT.service" 2>/dev/null || true
    rm -f "$UNIT_DIR/$UNIT.service" "$UNIT_DIR/$UPDATE_UNIT.service" "$UNIT_DIR/$UPDATE_UNIT.timer"
    systemctl daemon-reload
    cmd_remove
    log "Uninstalled. Cached lists remain in $CACHE_DIR."
}

case "${1:-}" in
    sample)    cmd_sample ;;
    apply)     cmd_apply ;;
    update)    cmd_update ;;
    remove)    cmd_remove ;;
    status)    cmd_status ;;
    install)   cmd_install ;;
    uninstall) cmd_uninstall ;;
    *) sed -n '/^# Usage/,/^set -euo/p' "$SCRIPT" | sed -e '$d' -e 's/^# \{0,1\}//'; exit 2 ;;
esac
