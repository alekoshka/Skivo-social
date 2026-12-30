"""Проверка и обработка аватара.

- Принимаются только настоящие изображения JPEG / PNG / WebP (по содержимому, не по
  расширению), не больше AVATAR_MAX_MB и 40 Мпикс (защита от «бомб распаковки»).
- Картинка пересохраняется заново: обрезка до квадрата, AVATAR_SIZE_PX, формат WebP.
  Метаданные (EXIF, в том числе GPS-координаты съёмки) при этом не переносятся.
"""
from __future__ import annotations

import io

from django.core.files.base import ContentFile

from .models import conf

ALLOWED_FORMATS = ('JPEG', 'PNG', 'WEBP')
MAX_PIXELS = 40_000_000


def process_avatar(uploaded) -> ContentFile:
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        uploaded.seek(0)
        with Image.open(uploaded, formats=ALLOWED_FORMATS) as probe:
            fmt = probe.format
            w, h = probe.size
            if fmt not in ALLOWED_FORMATS or w * h > MAX_PIXELS or min(w, h) < 16:
                raise ValueError('unsupported image')
            probe.verify()                     # битый / поддельный файл → исключение
        uploaded.seek(0)
        with Image.open(uploaded, formats=ALLOWED_FORMATS) as img:
            img = ImageOps.exif_transpose(img)  # поворот по EXIF, затем EXIF отбрасывается
            img = img.convert('RGBA' if img.mode in ('RGBA', 'LA', 'P') else 'RGB')
            size = conf()['AVATAR_SIZE_PX']
            img = ImageOps.fit(img, (size, size), method=Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format='WEBP', quality=86, method=4)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError('bad image') from exc
    return ContentFile(out.getvalue(), name='avatar.webp')
