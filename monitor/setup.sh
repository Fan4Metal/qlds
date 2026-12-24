#!/usr/bin/env bash
# Run from the repository root as the operator. Never change firewall settings here.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p monitor-local
if [[ ! -s monitor-local/password ]]; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(27))' >monitor-local/password
fi
if [[ ${1:-} == --geoip ]]; then
    tmp=$(mktemp monitor-local/city.XXXXXX)
    trap 'rm -f "$tmp"' EXIT
    fetched=0
    for month in "$(date -u +%Y-%m)" "$(date -u -d "$(date -u +%Y-%m-01) -1 day" +%Y-%m)"; do
        if curl -fsSL --connect-timeout 15 --max-time 300 \
            "https://download.db-ip.com/free/dbip-city-lite-$month.mmdb.gz" | gzip -dc >"$tmp"; then
            [[ -s $tmp ]] || continue
            python3 - "$tmp" <<'PY'
from pathlib import Path
import sys
with Path(sys.argv[1]).open("rb") as f:
    f.seek(-131072, 2)
    if b"\xab\xcd\xefMaxMind.com" not in f.read():
        raise SystemExit("Missing MMDB metadata")
PY
            mv -f "$tmp" monitor-local/city.mmdb
            fetched=1
            break
        fi
    done
    (( fetched )) || { echo "GeoIP download failed" >&2; exit 1; }
fi
if [[ $EUID -eq 0 ]]; then
    chown 1000:1000 monitor-local monitor-local/password
    if [[ -f monitor-local/city.mmdb ]]; then chown 1000:1000 monitor-local/city.mmdb; fi
elif [[ $EUID -ne 1000 ]]; then
    echo "Make monitor-local and its contents readable by container UID 1000." >&2
fi
echo "Login: admin. Password file: monitor-local/password"
