"""Параллельное скачивание архива SkatingVerse (48 ГБ) кусками с докачкой.

    python training/download.py [--threads 16]

Файл: ~/fja-data/skatingverse/videos.zip (папка — переменная FJA_DATA). Прогресс кусков — videos.zip.state.json;
прерванный запуск продолжается с того же места.
"""
import argparse
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

URL = ('https://www.modelscope.cn/api/v1/datasets/awei2003/1st_SkatingVerse_Dataset/repo'
       '?Revision=master&FilePath=1st_SkatingVerse_Challenge_Dataset_train_test_videos.zip')
SIZE = 47937689578
CHUNK = 64 * 1024 * 1024          # кусок задания
# Вне OneDrive/проекта: 48 ГБ не должны синхронизироваться в облако
DATA = Path(os.environ.get('FJA_DATA', Path.home() / 'fja-data')) / 'skatingverse'
OUT = DATA / 'videos.zip'
STATE = OUT.with_name(OUT.name + '.state.json')

lock = threading.Lock()


def load_state(n):
    if STATE.exists():
        return set(json.loads(STATE.read_text()))
    return set()


def save_state(done):
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(sorted(done)))
    tmp.replace(STATE)


def fetch(idx, fh_path):
    start = idx * CHUNK
    end = min(SIZE, start + CHUNK) - 1
    for attempt in range(20):
        try:
            req = urllib.request.Request(URL, headers={'Range': f'bytes={start}-{end}',
                                                       'User-Agent': 'fja-downloader'})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if len(data) != end - start + 1:
                raise IOError(f'short read {len(data)}')
            with open(fh_path, 'r+b') as fh:
                fh.seek(start)
                fh.write(data)
            return
        except Exception as exc:  # noqa: BLE001 — сеть: повторяем
            time.sleep(min(60, 2 ** attempt))
            last = exc
    raise RuntimeError(f'chunk {idx}: {last}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--threads', type=int, default=16)
    args = ap.parse_args()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    n = (SIZE + CHUNK - 1) // CHUNK
    if not OUT.exists() or OUT.stat().st_size != SIZE:
        if STATE.exists():
            STATE.unlink()
        with open(OUT, 'wb') as fh:
            fh.truncate(SIZE)
    done = load_state(n)
    todo = [i for i in range(n) if i not in done]
    print(f'кусков {n}, готово {len(done)}, осталось {len(todo)}', flush=True)
    t0, got = time.time(), 0

    def worker():
        nonlocal got
        while True:
            with lock:
                if not todo:
                    return
                i = todo.pop(0)
            fetch(i, OUT)
            with lock:
                done.add(i)
                got += 1
                save_state(done)
                if got % 10 == 0:
                    mb = got * CHUNK / 1e6 / (time.time() - t0)
                    left = (n - len(done)) * CHUNK / 1e6 / max(mb, 1e-6) / 60
                    print(f'{len(done)}/{n}  {mb:.1f} МБ/с  осталось ~{left:.0f} мин', flush=True)

    threads = [threading.Thread(target=worker) for _ in range(args.threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if len(done) == n:
        print('Готово', flush=True)


if __name__ == '__main__':
    main()
