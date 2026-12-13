#!/bin/sh
# Автообновление: если в GitHub (ветка main) появилось новое — забрать и пересобрать сайт.
# Запускается таймером skivo-update.timer каждые 5 минут. Без изменений ничего не делает.
set -eu
cd /opt/skivo
git fetch -q origin main
if [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ]; then
    exit 0
fi
echo "Обновление $(git rev-parse --short HEAD) -> $(git rev-parse --short origin/main)"
git reset -q --hard origin/main
# новые systemd-файлы из репозитория (если менялись)
cp deploy/skivo-*.service deploy/skivo-*.timer /etc/systemd/system/ && systemctl daemon-reload
cd deploy
docker compose up -d --build
docker image prune -f
