"""Permission-checked media delivery with bounded, streaming HTTP ranges."""
import mimetypes
import os
import re
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.utils._os import safe_join

RANGE_RE = re.compile(r'bytes=(\d*)-(\d*)')
SAFE_TYPES = {'video/mp4', 'video/quicktime', 'video/webm', 'video/x-msvideo',
              'video/x-matroska', 'video/x-m4v', 'image/png', 'image/jpeg', 'image/webp'}


def _allowed(request, path: str) -> bool:
    from django.db.models import Q
    from profiles.models import Profile
    from profiles.social import can_view_profile
    from .models import JumpReport, Video
    from .permissions import can_view_video, _is_staff

    if path.startswith(('videos/', 'poses/')):
        video = Video.objects.filter(Q(original=path) | Q(slowed=path) | Q(skeleton=path)
                                     | Q(thumbnail=path) | Q(pose_data=path)).first()
        return video is not None and can_view_video(request.user, video)
    if path.startswith('charts/'):
        parts = path.split('/')
        report = (JumpReport.objects.filter(pk=parts[1]).select_related('video').first()
                  if len(parts) == 3 and parts[1].isdigit() and len(parts[1]) <= 18 and parts[2].endswith('.png') else None)
        return report is not None and can_view_video(request.user, report.video)
    if path.startswith('avatars/'):
        profile = Profile.objects.filter(avatar=path).select_related('user').first()
        return profile is not None and (_is_staff(request.user) or
                                         can_view_profile(request.user, profile.user))
    return False


def _iter_range(path, start, remaining):
    with path.open('rb') as fh:
        fh.seek(start)
        while remaining:
            data = fh.read(min(64 * 1024, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _protected(response):
    response['Accept-Ranges'] = 'bytes'
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def serve(request, path, document_root=None):
    # Reject alternate path spellings and symlinks outside the media root.
    if '\\' in path or path.startswith('/') or any(p in ('', '.', '..') for p in path.split('/')):
        raise Http404
    if not _allowed(request, path):
        raise Http404
    try:
        root = Path(document_root).resolve()
        full = Path(safe_join(str(root), path)).resolve()
        if not full.is_relative_to(root):
            raise Http404
    except (ValueError, OSError, SuspiciousFileOperation) as exc:
        raise Http404 from exc
    if not full.is_file():
        raise Http404
    size = full.stat().st_size
    ctype = mimetypes.guess_type(str(full))[0] or 'application/octet-stream'
    if ctype not in SAFE_TYPES:
        return _protected(FileResponse(full.open('rb'), as_attachment=True,
                                       filename=full.name, content_type='application/octet-stream'))
    raw_range = request.headers.get('Range', '')
    m = RANGE_RE.fullmatch(raw_range)
    if not raw_range:
        return _protected(FileResponse(full.open('rb'), content_type=ctype))
    if m and (m.group(1) or m.group(2)) and size:
        try:
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start, end = max(0, size - int(m.group(2))), size - 1
            if 0 <= start <= end < size:
                resp = StreamingHttpResponse(_iter_range(full, start, end - start + 1),
                                             status=206, content_type=ctype)
                resp['Content-Range'] = f'bytes {start}-{end}/{size}'
                resp['Content-Length'] = str(end - start + 1)
                return _protected(resp)
        except ValueError:
            pass
    resp = HttpResponse(status=416)
    resp['Content-Range'] = f'bytes */{size}'
    return _protected(resp)


__all__ = ['serve', 'os']
