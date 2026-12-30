#!/bin/sh
# Ночная резервная копия: база (снимок SQLite, хранится 14 дней) + зеркало видео.
# Вдобавок OVH каждый день сохраняет копию всего сервера (входит в тариф VPS).
set -eu
umask 077
DATA=/srv/skivo
OUT="$DATA/backups"
STAMP=$(date +%Y-%m-%d)
mkdir -p "$OUT/db" "$OUT/media"
chmod 700 "$OUT" "$OUT/db" "$OUT/media"
# .backup даёт целостную копию даже во время работы сайта
sqlite3 "$DATA/db/db.sqlite3" ".backup '$OUT/db/db-$STAMP.sqlite3'"
gzip -f "$OUT/db/db-$STAMP.sqlite3"
find "$OUT/db" -name 'db-*.sqlite3.gz' -mtime +14 -delete
rsync -a --delete "$DATA/media/" "$OUT/media/"
echo "Копия $STAMP готова"
