# syntax=docker/dockerfile:1
#
# Quake Live dedicated server with minqlx, published as ghcr.io/fan4metal/qlds
# by .github/workflows/image.yml. A slimmer, maintained replacement for the
# quakeliveserverstandards/ql-server image (Debian 10, Python 3.7, built 2022):
#
#   - multi-stage: steamcmd, the compiler and Python headers stay in the build
#     stages, the final image holds only the server files and their runtime
#     dependencies;
#   - Debian 12 with its own packages of the minqlx Python dependencies
#     (redis, hiredis, pyzmq, requests), no pip;
#   - no Steam client state from the build (the stock image ships a 2022 Steam
#     CM server list that stopped working), the server's bundled Steam client
#     asks Steam for current servers on start;
#   - `docker stop` ends the server at once: it catches SIGTERM and SIGINT
#     but never exits on them, so Docker used to kill it after its 10 s timeout
#     anyway; STOPSIGNAL sends that SIGKILL straight away.
#
# The layout matches the stock image (user steam, uid 1000, server in
# /home/steam/ql), so compose.yml mounts the same paths.
#
# Build locally:
#   docker build -t qlds:local .

ARG DEBIAN_RELEASE=bookworm

# --- Quake Live dedicated server, downloaded with steamcmd -------------------
FROM cm2network/steamcmd:latest AS qlds
ARG QL_APPID=349090
RUN set -eux \
    # steamcmd often fails the first app_update after updating itself
    # ("Missing configuration", exit 8) and succeeds when run again.
    && for attempt in 1 2 3; do \
        "${STEAMCMDDIR}/steamcmd.sh" +force_install_dir /home/steam/qlds \
            +login anonymous +app_update "${QL_APPID}" validate +quit \
        && break; \
        [ "$attempt" -lt 3 ] || exit 1; \
        sleep 5; \
    done \
    && test -x /home/steam/qlds/qzeroded.x64 \
    && cd /home/steam/qlds \
    # Not needed by the x64 server: the 32-bit binary and launcher, steamcmd's
    # bookkeeping (Workshop content comes from the `steamapps` volume).
    && rm -rf qzeroded.x86 run_server_x86.sh steamapps

# --- minqlx, compiled against the runtime image's Python ---------------------
FROM debian:${DEBIAN_RELEASE}-slim AS minqlx
# Latest minqlx master (2023-08-13): has the Python 3.7+ C-API fixes and the
# thread exception handling that the v0.5.3 tag (2020) lacks.
ARG MINQLX_REF=fbdd915185337791d8e209dc4b686a1ee60d3721
# Stock plugins shipped as a fallback when no plugins directory is mounted.
ARG MINQLX_PLUGINS_REF=3fabae31247abf6ca48d59a943b64c76c39ea1f5
RUN set -eux \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates git build-essential python3 python3-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -eux \
    # Full clone: the version string comes from `git describe --tags`.
    && git clone https://github.com/MinoMino/minqlx.git minqlx \
    && git -C minqlx checkout --quiet "${MINQLX_REF}" \
    && make -C minqlx \
    && git clone https://github.com/MinoMino/minqlx-plugins.git minqlx-plugins \
    && git -C minqlx-plugins checkout --quiet "${MINQLX_PLUGINS_REF}" \
    && rm -rf minqlx-plugins/.git

# --- Runtime -----------------------------------------------------------------
FROM debian:${DEBIAN_RELEASE}-slim

LABEL org.opencontainers.image.title="qlds" \
      org.opencontainers.image.description="Quake Live dedicated server with minqlx" \
      org.opencontainers.image.source="https://github.com/Fan4Metal/qlds"

# libpython3 is embedded by minqlx.x64.so; python3 itself must be on PATH too,
# minqlx's embedded interpreter derives its prefix from it. ca-certificates for
# HTTPS from plugins (requests) and the Steam client.
RUN set -eux \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates libpython3.11 python3 \
        python3-redis python3-hiredis python3-zmq python3-requests \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash steam

COPY --link --from=qlds --chown=1000:1000 /home/steam/qlds /home/steam/ql
COPY --link --from=minqlx --chown=1000:1000 \
    /src/minqlx/bin/minqlx.x64.so \
    /src/minqlx/bin/minqlx.zip \
    /src/minqlx/bin/run_server_x64_minqlx.sh \
    /home/steam/ql/
COPY --link --from=minqlx --chown=1000:1000 /src/minqlx-plugins /home/steam/ql/minqlx-plugins

USER steam
WORKDIR /home/steam

# See the header: the server has no clean shutdown on a signal.
STOPSIGNAL SIGKILL

# Runtime cvars come from environment variables, as in the stock image; unset
# ones fall back to the same defaults. `exec` all the way down (here and in
# run_server_x64_minqlx.sh) makes the server PID 1, the target of STOPSIGNAL.
CMD set -eu \
    && INSTALLED_QLX_PLUGINS="$(find ql/minqlx-plugins -maxdepth 1 -name '*.py' ! -name '__init__.py' -exec basename {} .py \; | sort | paste -sd, -)" \
    && export NET_PORT="${NET_PORT:-27960}" \
    && export ZMQ_STATS_PORT="${ZMQ_STATS_PORT:-$NET_PORT}" \
    && export ZMQ_RCON_PORT="${ZMQ_RCON_PORT:-$((NET_PORT + 1000))}" \
    && export SERVERSTARTUP="${SERVERSTARTUP:-startRandomMap}" \
    && export QLX_PLUGINS="${QLX_PLUGINS:-$INSTALLED_QLX_PLUGINS}" \
    && exec ./ql/run_server_x64_minqlx.sh \
        +set net_port "${NET_PORT}" \
        +set zmq_rcon_port "${ZMQ_RCON_PORT}" \
        +set zmq_stats_port "${ZMQ_STATS_PORT}" \
        +set serverstartup "${SERVERSTARTUP}" \
        +set qlx_plugins "${QLX_PLUGINS}" \
        ${SV_HOSTNAME:++set sv_hostname ${SV_HOSTNAME}} \
        ${SV_TAGS:++set sv_tags ${SV_TAGS}} \
        ${G_PASSWORD:++set g_password ${G_PASSWORD}} \
        ${SV_MAXCLIENTS:++set sv_maxClients ${SV_MAXCLIENTS}} \
        ${SV_PRIVATECLIENTS:++set sv_privateClients ${SV_PRIVATECLIENTS}} \
        ${SV_PRIVATEPASSWORD:++set sv_privatePassword ${SV_PRIVATEPASSWORD}} \
        ${COM_HUNKMEGS:++set com_hunkMegs ${COM_HUNKMEGS}}
