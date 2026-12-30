#!/bin/sh
# Первичная настройка чистого сервера Ubuntu 24.04 под Skivo. Запуск один раз:
#   sudo sh server-setup.sh skivo-app.duckdns.org
# Повторный запуск безопасен: уже сделанное пропускается.
set -eu
umask 077
DOMAIN="${1:?укажите домен, например skivo-app.duckdns.org}"
REPO="${SKIVO_REPO_URL:-https://github.com/alekoshka/Skivo-social.git}"
RELEASE="${SKIVO_RELEASE_SHA:?Set the full independently reviewed commit SHA before installation}"
printf '%s' "$RELEASE" | grep -Eq '^[0-9a-f]{40}$' || exit 1
APP=/opt/skivo
DATA=/srv/skivo
export DEBIAN_FRONTEND=noninteractive

echo "== система и пакеты"
apt-get update -q
apt-get -y -q upgrade
apt-get -y -q install docker.io docker-compose-v2 git ufw unattended-upgrades sqlite3 rsync
systemctl enable --now docker

echo "== автоустановка обновлений безопасности"
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "== брандмауэр: только SSH и веб"
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo "== файл подкачки 4 ГБ (запас памяти при обработке видео)"
if [ ! -f /swapfile ]; then
    fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== вход по SSH только по ключу (если ключ уже добавлен)"
if [ -s /home/ubuntu/.ssh/authorized_keys ] || [ -s /root/.ssh/authorized_keys ]; then
    printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/60-skivo.conf
    systemctl reload ssh || systemctl reload sshd || true
fi

echo "== код сайта"
if [ ! -d "$APP/.git" ]; then git clone "$REPO" "$APP"; fi
git -C "$APP" fetch origin main
git -C "$APP" merge-base --is-ancestor "$RELEASE" origin/main
git -C "$APP" checkout --detach "$RELEASE"

echo "== хранилище: база, видео, резервные копии (uid 1000 — пользователь в контейнере)"
mkdir -p "$DATA/db" "$DATA/media" "$DATA/backups" "$DATA/geoip"
chown -R 1000:1000 "$DATA/db" "$DATA/media"
chmod 700 "$DATA/backups"
printf '%s\n' "$RELEASE" > "$DATA/approved-release"
chmod 600 "$DATA/approved-release"

# база стран DB-IP: положить вручную в $DATA/geoip/dbip-country-lite.mmdb (с сервера не скачивается)

echo "== настройки сайта (deploy/.env, только для root)"
ENV="$APP/deploy/.env"
if [ ! -f "$ENV" ]; then
    SECRET=$(head -c 48 /dev/urandom | base64 | tr -d '\n/+=')
    printf 'SKIVO_DOMAIN=%s\nDJANGO_SECRET_KEY=%s\nOPENROUTER_API_KEY=\nFJA_SLOWMO_FALLBACK=mci\n' "$DOMAIN" "$SECRET" > "$ENV"
fi
chmod 600 "$ENV"

echo "== резервные копии каждую ночь и проверка только явно одобренного релиза каждые 5 минут"
cp "$APP/deploy/skivo-backup.service" "$APP/deploy/skivo-backup.timer" \
   "$APP/deploy/skivo-update.service" "$APP/deploy/skivo-update.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now skivo-backup.timer skivo-update.timer

echo "== запуск"
cd "$APP/deploy"
docker compose up -d --build
docker image prune -f
echo "Готово: https://$DOMAIN"
