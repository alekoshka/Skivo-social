"""Скачивает внешние файлы: модель позы MediaPipe, RIFE (rife-ncnn-vulkan), базу GeoIP.

    python manage.py download_models            # чего не хватает
    python manage.py download_models --geoip    # обновить только базу IP (раз в месяц)
    python manage.py download_models --no-rife  # сервер без GPU (Docker / Hugging Face)
"""
import datetime as dt
import gzip
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Скачать модель позы, RIFE и базу GeoIP'

    def add_arguments(self, parser):
        parser.add_argument('--geoip', action='store_true', help='обновить только базу GeoIP')
        parser.add_argument('--force', action='store_true', help='скачать заново')
        parser.add_argument('--no-rife', action='store_true',
                            help='без RIFE (сервер без GPU: замедление на CPU через FFmpeg)')

    def handle(self, *args, geoip=False, force=False, no_rife=False, **opts):
        if not geoip:
            self.pose(force)
            if not no_rife:
                self.rife(force)
        self.geoip(force or geoip)

    def _download(self, url: str, dst: Path):
        self.stdout.write(f'Скачиваю {url}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + '.part')
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(dst)

    def pose(self, force):
        from analyzer.services.pose import ensure_model
        path = Path(settings.ANALYZER['POSE_MODEL_PATH'])
        if force and path.exists():
            path.unlink()
        ensure_model()
        self.stdout.write(self.style.SUCCESS(f'Модель позы: {path}'))

    def rife(self, force):
        binary = Path(settings.ANALYZER['RIFE_BINARY'])
        if binary.exists() and not force:
            self.stdout.write(self.style.SUCCESS(f'RIFE: {binary}'))
            return
        target = binary.parent
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'rife.zip'
            self._download(settings.ANALYZER['RIFE_URL'], archive)
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp)
            root = next(p for p in Path(tmp).iterdir() if p.is_dir())
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(root), str(target))
        self.stdout.write(self.style.SUCCESS(f'RIFE: {binary}'))

    def geoip(self, force):
        path = Path(settings.GEOIP_DATABASE)
        if path.exists() and not force:
            self.stdout.write(self.style.SUCCESS(f'GeoIP: {path}'))
            return
        today = dt.date.today()
        months = [today, today.replace(day=1) - dt.timedelta(days=1)]  # этот и прошлый месяц
        with tempfile.TemporaryDirectory() as tmp:
            gz = Path(tmp) / 'db.mmdb.gz'
            for d in months:
                url = settings.GEOIP_DATABASE_URL.format(year=d.year, month=d.month)
                try:
                    self._download(url, gz)
                    break
                except Exception as exc:
                    self.stdout.write(f'  нет: {exc}')
            else:
                raise SystemExit('Не удалось скачать базу GeoIP')
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(gz, 'rb') as src, open(path, 'wb') as out:
                shutil.copyfileobj(src, out)
        from analyzer.geo import reset_reader
        reset_reader()
        self.stdout.write(self.style.SUCCESS(f'GeoIP: {path} (IP Geolocation by DB-IP, CC BY 4.0)'))
