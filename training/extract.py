"""Позы для клипов SkatingVerse — той же моделью №1 (MediaPipe), что и на сайте.

    python training/extract.py [--workers 10] [--none-per-class 500]

Читает клипы прямо из videos.zip (без распаковки 96 ГБ). Работает параллельно со
скачиванием (training/download.py): берёт клипы, чьи байты уже скачаны, и ждёт остальные.
Результат: ~/fja-data/skatingverse/poses/<имя>.npz (PoseSequence). Повторный запуск
пропускает готовые.

Берутся все прыжки и по `--none-per-class` клипов вращений, дорожек и «No Basic»
(класс «не прыжок»).
"""
import argparse
import io
import json
import os
import random
import struct
import sys
import tempfile
import time
import urllib.request
import zlib
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'training'))

from download import CHUNK, DATA, SIZE, STATE, URL  # noqa: E402

ZIP = DATA / 'videos.zip'
POSES = DATA / 'poses'
NON_JUMP = {3, 4, 5, 12, 27}   # вращения, No Basic, Sequence


def labels() -> dict[str, int]:
    out = {}
    for line in (DATA / 'train.txt').read_text(encoding='utf-8').splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = int(parts[1])
    return out


def zip_directory() -> dict[str, list[int]]:
    """{имя: [смещение локального заголовка, сжатый размер, метод]} — из хвоста архива."""
    cache = DATA / 'zipdir.json'
    if cache.exists():
        return json.loads(cache.read_text())
    import zipfile
    n = 16 * 1024 * 1024
    req = urllib.request.Request(URL, headers={'Range': f'bytes={SIZE - n}-{SIZE - 1}'})
    tail = urllib.request.urlopen(req, timeout=300).read()

    class Tail(io.RawIOBase):
        pos = 0
        def seekable(self): return True
        def readable(self): return True
        def tell(self): return self.pos
        def seek(self, o, w=0):
            self.pos = o if w == 0 else (self.pos + o if w == 1 else SIZE + o)
            return self.pos
        def readinto(self, b):
            d = tail[self.pos - (SIZE - n):][:len(b)]
            b[:len(d)] = d
            self.pos += len(d)
            return len(d)

    z = zipfile.ZipFile(io.BufferedReader(Tail(), 1 << 16))
    d = {Path(i.filename).stem: [i.header_offset, i.compress_size, i.compress_type]
         for i in z.infolist() if i.filename.startswith('train_videos/') and i.filename.endswith('.mp4')}
    cache.write_text(json.dumps(d))
    return d


def ready(done: set, off: int, size: int) -> bool:
    first, last = off // CHUNK, (off + size + 4096) // CHUNK
    return all(i in done for i in range(first, min(last, (SIZE - 1) // CHUNK) + 1))


def read_member(off: int, csize: int, method: int) -> bytes:
    with open(ZIP, 'rb') as fh:
        fh.seek(off)
        hdr = fh.read(30)
        if hdr[:4] != b'PK\x03\x04':
            raise IOError('bad local header')
        nlen, elen = struct.unpack('<HH', hdr[26:30])
        fh.seek(off + 30 + nlen + elen)
        raw = fh.read(csize)
    return zlib.decompress(raw, -15) if method == 8 else raw


_est = None


def work(item):
    global _est
    name, off, csize, method = item
    out = POSES / f'{name}.npz'
    if out.exists():
        return name, 'skip'
    try:
        if _est is None:
            from analyzer.services.pose import MediaPipePoseEstimator
            _est = MediaPipePoseEstimator(ROOT / 'ml_models' / 'pose_landmarker_full.task')
        data = read_member(off, csize, method)
        fd, tmp = tempfile.mkstemp(suffix='.mp4')
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
        try:
            pose = _est.estimate(tmp, slowmo=1.0)
        finally:
            os.unlink(tmp)
        part = out.with_suffix('.part.npz')
        pose.save(part)
        part.replace(out)
        return name, 'ok'
    except Exception as exc:  # noqa: BLE001 — один битый клип не должен ронять всё
        (POSES / f'{name}.err').write_text(str(exc), encoding='utf-8')
        return name, f'err {exc}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--workers', type=int, default=10)
    ap.add_argument('--none-per-class', type=int, default=500)
    args = ap.parse_args()
    POSES.mkdir(parents=True, exist_ok=True)
    lab = labels()
    zdir = zip_directory()
    rnd = random.Random(0)
    chosen = [n for n, c in lab.items() if c not in NON_JUMP]
    for c in sorted(NON_JUMP):
        pool = sorted(n for n, k in lab.items() if k == c)
        chosen += rnd.sample(pool, min(args.none_per_class, len(pool)))
    chosen = [n for n in chosen if n in zdir]
    todo = {n for n in chosen if not (POSES / f'{n}.npz').exists() and not (POSES / f'{n}.err').exists()}
    print(f'выбрано {len(chosen)}, осталось {len(todo)}', flush=True)
    t0, n_ok = time.time(), 0
    with Pool(args.workers) as p:
        while todo:
            done = set(json.loads(STATE.read_text())) if STATE.exists() else set()
            # сначала прыжки (на них учится распознавание), потом вращения и дорожки
            order = sorted(todo, key=lambda n: (lab[n] in NON_JUMP, n))
            batch = [(n, *zdir[n]) for n in order if ready(done, zdir[n][0], zdir[n][1])]
            if not batch:
                time.sleep(60)
                continue
            for name, status in p.imap_unordered(work, batch, chunksize=1):
                todo.discard(name)
                n_ok += status == 'ok'
                if status.startswith('err'):
                    print(name, status, flush=True)
                if n_ok and n_ok % 100 == 0 and status == 'ok':
                    rate = n_ok / (time.time() - t0)
                    print(f'готово {len(chosen) - len(todo)}/{len(chosen)}  {rate * 60:.0f} клипов/мин', flush=True)
    print('Готово', flush=True)


if __name__ == '__main__':
    main()
