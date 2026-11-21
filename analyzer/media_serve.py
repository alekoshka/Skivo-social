"""Раздача медиа в разработке с поддержкой HTTP Range (206 Partial Content).

Стандартный django.views.static.serve отдаёт файл целиком и не понимает Range — тогда
браузер не может перемотать <video> дальше уже загруженного куска («Показать момент»,
синхронизация двух видео). В продакшене медиа отдаёт веб-сервер (nginx), он Range умеет.
"""
import mimetypes
import os
import re
from pathlib import Path

from django.http import FileResponse, Http404, HttpResponse
from django.utils._os import safe_join

RANGE_RE = re.compile(r'bytes=(\d*)-(\d*)')


def serve(request, path, document_root=None):
    try:
        full = Path(safe_join(str(document_root), path))
    except Exception as exc:
        raise Http404 from exc
    if not full.is_file():
        raise Http404
    size = full.stat().st_size
    ctype = mimetypes.guess_type(str(full))[0] or 'application/octet-stream'
    m = RANGE_RE.match(request.headers.get('Range', ''))
    if not m or (not m.group(1) and not m.group(2)):
        resp = FileResponse(open(full, 'rb'), content_type=ctype)
        resp['Accept-Ranges'] = 'bytes'
        return resp
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:                                   # bytes=-N — последние N байт
        start, end = max(0, size - int(m.group(2))), size - 1
    if start >= size:
        resp = HttpResponse(status=416)
        resp['Content-Range'] = f'bytes */{size}'
        return resp
    end = min(end, size - 1)
    with open(full, 'rb') as fh:
        fh.seek(start)
        data = fh.read(end - start + 1)
    resp = HttpResponse(data, status=206, content_type=ctype)
    resp['Content-Range'] = f'bytes {start}-{end}/{size}'
    resp['Accept-Ranges'] = 'bytes'
    resp['Content-Length'] = str(len(data))
    return resp


__all__ = ['serve', 'os']
