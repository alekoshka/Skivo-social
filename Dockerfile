# Образ для демо на Hugging Face Spaces (Docker, бесплатный CPU). Локально:
#   docker build -t skivo . && docker run -p 7860:7860 -e DJANGO_EMBED_HF=0 skivo
FROM python:3.12-slim

# библиотеки для OpenCV и MediaPipe
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 libegl1 libgles2 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face запускает контейнер от пользователя с uid 1000
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user . .

ENV DJANGO_DEBUG=0 \
    DJANGO_SERVE_MEDIA=1 \
    DJANGO_EMBED_HF=1 \
    DJANGO_ALLOWED_HOSTS=.hf.space,localhost,127.0.0.1 \
    DJANGO_CSRF_TRUSTED_ORIGINS=https://*.hf.space \
    DJANGO_DB_PATH=/app/data/db.sqlite3 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

# модель позы и база GeoIP (RIFE не нужен: GPU нет, замедление на CPU через FFmpeg)
RUN mkdir -p data media \
    && (DJANGO_SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(64))') python manage.py download_models --no-rife || true) \
    && test -f ml_models/pose_landmarker_full.task \
    && DJANGO_SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(64))') python manage.py collectstatic --noinput \
    && rm -f data/db.sqlite3 && chown -R user:user /app

USER user
EXPOSE 7860
CMD ["sh", "start.sh"]
