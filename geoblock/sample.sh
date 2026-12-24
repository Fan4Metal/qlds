#!/usr/bin/env bash
# Called every minute by the systemd timer as root. No firewall changes.
set -euo pipefail
dir=/run/qlds-geoblock
gid=${1:-1000}
[[ $gid =~ ^[0-9]+$ ]]
mkdir -p -m 755 "$dir"
file=$(mktemp "$dir/.sample.XXXXXX")
trap 'rm -f "$file"' EXIT
{
    date +%s
    ipset save qlds-udp-sample | awk '$1=="add" { print $3 }'
} >"$file"
chgrp "$gid" "$file"
chmod 640 "$file"
mv -f "$file" "$dir/denied"
