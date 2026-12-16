#!/bin/bash
# Server launcher, bind-mounted by compose.yml over minqlx's
# ql/run_server_x64_minqlx.sh, which the image's CMD runs. Mounting over that
# file keeps the image's CMD (and the custom Dockerfile's) as it is.
#
# Before starting the server it drops the Steam CM server list cached in the
# Steam client's config.vdf. The image ships a list from 2022 whose first
# entry, 155.133.250.139, went dead in December 2026: the server's Steam client
# kept retrying that one address ("Failed to connect to Steam servers"), so the
# server never logged on to Steam and dropped out of every server browser.
# Without the cached list the client asks Steam's directory API for current
# servers on each start. The client does not write the list back, so the
# removal is needed on every start of a freshly created container, and is a
# no-op otherwise.
STEAM_CONFIG=/home/steam/Steam/config/config.vdf
if [[ -w $STEAM_CONFIG ]] && grep -q '^[[:space:]]*"CM"[[:space:]]' "$STEAM_CONFIG"; then
    sed -i '/^[[:space:]]*"CM"[[:space:]]/d' "$STEAM_CONFIG" \
        && echo "run-server.sh: removed the cached Steam CM list from $STEAM_CONFIG"
fi

# The stock minqlx launcher from here on.
cd "$(dirname "$0")"
export LD_PRELOAD=$LD_PRELOAD:./minqlx.x64.so
LD_LIBRARY_PATH="./linux64:$LD_LIBRARY_PATH" exec ./qzeroded.x64 +set zmq_stats_enable 1 "$@"
