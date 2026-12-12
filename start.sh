#!/bin/sh
# Запуск на сервере: база (на бесплатном тарифе она временная) → gunicorn на порту $PORT (по умолчанию 7860)
set -e
if [ -z "$DJANGO_SECRET_KEY" ]; then
    DJANGO_SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(50))')
    export DJANGO_SECRET_KEY
fi
python manage.py migrate --noinput
# один процесс: обработка видео идёт в фоновых потоках этого процесса
exec gunicorn FigureJumpAnalyzer.wsgi:application --bind 0.0.0.0:${PORT:-7860} \
    --workers 1 --threads 8 --timeout 600 --access-logfile -
