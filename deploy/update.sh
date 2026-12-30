#!/bin/sh
# A trusted administrator explicitly approves a full commit SHA in /srv/skivo/approved-release.
# The timer may fetch candidate code, but must not deploy arbitrary pushes.
set -eu
cd /opt/skivo
approval=/srv/skivo/approved-release
[ -f "$approval" ] || exit 0
[ "$(stat -c '%u:%a' "$approval")" = '0:600' ] || { echo 'Invalid approval file permissions'; exit 1; }
target=$(cat "$approval")
printf '%s' "$target" | grep -Eq '^[0-9a-f]{40}$' || exit 1
git fetch -q origin main
git merge-base --is-ancestor "$target" origin/main || exit 1
[ "$(git rev-parse HEAD)" != "$target" ] || exit 0
echo "Deploying approved commit $target"
git reset --hard "$target"
cd deploy
docker compose up -d --build
