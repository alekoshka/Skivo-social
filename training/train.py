"""Обучение распознавания прыжка на SkatingVerse → ml_models/jump_classifier.onnx (+ .json).

    python training/train.py [--epochs 80] [--rebuild]

1. Набор: позы из training/extract.py → та же предобработка, что на сайте
   (cleanup.fix_left_right → features.compute → отрыв по RuleBasedAssessor → learned.sequence),
   плюс зеркальная копия каждого клипа (прыжок с вращением в другую сторону).
2. Сеть: временная свёрточная (TCN) с двумя выходами — вид (7 классов) и обороты (1–4).
3. Проверка: отложенные 15 % клипов (случайно). Номеров трансляций в SkatingVerse нет:
   префикс имени — порядковый номер элемента в программе, а «_sub» — дорожка того же клипа;
   клип и его «_sub» всегда попадают в одну часть.
4. Экспорт ONNX и отчёт с точностью и матрицей ошибок.
"""
import argparse
import json
import sys
import time
from datetime import date
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'training'))

from download import DATA  # noqa: E402

from analyzer.services.assessment import learned  # noqa: E402
from analyzer.services.assessment.base import PoseSequence  # noqa: E402
from analyzer.services.assessment.cleanup import fix_left_right  # noqa: E402
from analyzer.services.assessment.features import compute  # noqa: E402
from analyzer.services.assessment.rule_based import RuleBasedAssessor  # noqa: E402

KIND_OF = {'Toeloop': 'T', 'Salchow': 'S', 'Loop': 'Lo', 'Flip': 'F', 'Lutz': 'Lz', 'Axel': 'A'}
OUT = ROOT / 'ml_models' / 'jump_classifier.onnx'
CACHE = DATA / 'dataset_v1.npz'


def class_map() -> dict[int, tuple[str, int]]:
    """id SkatingVerse → (вид, обороты); не прыжок → ('none', 0)."""
    out = {}
    for line in (DATA / 'mapping.txt').read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        name, cid = line.rsplit(None, 1)
        name = name.strip()
        kind = next((k for w, k in KIND_OF.items() if name.endswith(w)), None)
        out[int(cid)] = (kind, int(name[0])) if kind and name[0].isdigit() else ('none', 0)
    return out


def featurize(path: str):
    """Признаки клипа: (2, T, C) — оригинал и зеркало; и найден ли полёт."""
    rb = RuleBasedAssessor()
    pose0 = PoseSequence.load(path)
    xs, air = [], False
    for pose in (pose0, learned.mirror_pose(pose0)):
        pose, _ = fix_left_right(pose, rb.c['MAX_TORSO_TWIST_DEG'])
        f = compute(pose, rb.c['ICE_WINDOW_S'])
        found = rb._find_air(f)
        a = rb._takeoff(f, found[0]) if found else None
        air = air or found is not None
        xs.append(learned.sequence(pose, f, a))
    return np.stack(xs).astype(np.float16), air


def build(workers: int):
    cmap = class_map()
    lab = {}
    for line in (DATA / 'train.txt').read_text(encoding='utf-8').splitlines():
        p = line.split()
        if len(p) == 2:
            lab[p[0]] = int(p[1])
    files = sorted((DATA / 'poses').glob('*.npz'))
    files = [p for p in files if p.stem in lab and not p.name.endswith('.part.npz')]
    print(f'клипов с позами: {len(files)}', flush=True)
    xs, kinds, revs, groups, air, names = [], [], [], [], [], []
    with Pool(workers) as pool:
        for p, res in zip(files, pool.imap(featurize, [str(p) for p in files], chunksize=8)):
            x, has_air = res
            kind, rv = cmap[lab[p.stem]]
            xs.append(x)
            kinds.append(learned.KINDS7.index(kind))
            revs.append(rv - 1 if rv else -1)
            groups.append(p.stem.removesuffix('_sub').split('_', 1)[-1])
            air.append(has_air)
            names.append(p.stem)
    np.savez_compressed(CACHE, x=np.stack(xs), kind=np.array(kinds), revs=np.array(revs),
                        pre_s=np.array(learned.PRE_S),
                        group=np.array(groups), air=np.array(air), name=np.array(names))


def make_model(n_ch: int):
    import torch
    from torch import nn

    class Block(nn.Module):
        def __init__(self, ch, dil, drop):
            super().__init__()
            self.net = nn.Sequential(
                nn.Conv1d(ch, ch, 5, padding=2 * dil, dilation=dil), nn.BatchNorm1d(ch), nn.GELU(),
                nn.Dropout(drop),
                nn.Conv1d(ch, ch, 3, padding=1), nn.BatchNorm1d(ch))
            self.act = nn.GELU()

        def forward(self, x):
            return self.act(x + self.net(x))

    class Net(nn.Module):
        def __init__(self, n_ch, width=160, drop=0.25):
            super().__init__()
            self.inp = nn.Sequential(nn.Conv1d(n_ch, width, 1), nn.BatchNorm1d(width), nn.GELU())
            self.blocks = nn.Sequential(*[Block(width, d, drop) for d in (1, 2, 4, 8, 1, 2, 4)])
            self.att = nn.Conv1d(width, 1, 1)
            self.kind = nn.Sequential(nn.Dropout(drop), nn.Linear(2 * width, len(learned.KINDS7)))
            self.revs = nn.Sequential(nn.Dropout(drop), nn.Linear(2 * width, 4))

        def forward(self, x):                     # x: (B, T, C)
            h = self.blocks(self.inp(x.transpose(1, 2)))
            w = torch.softmax(self.att(h), dim=-1)
            pooled = torch.cat([(h * w).sum(-1), h.amax(-1)], dim=1)
            return self.kind(pooled), self.revs(pooled)

    return Net(n_ch)


def augment(x, rng):
    """x: (B, T, C) numpy. Сдвиг по времени, масштаб, шум, выпадение точек."""
    B, T, C = x.shape
    out = np.empty_like(x)
    nj = len(learned.JOINTS) * 2
    for i in range(B):
        s = int(rng.integers(-4, 5))             # ±0.16 с
        xi = np.roll(x[i], s, axis=0)
        if s > 0:
            xi[:s] = 0
        elif s < 0:
            xi[s:] = 0
        xi = xi.copy()
        xi[:, :nj] *= rng.uniform(0.9, 1.1)
        xi[:, :nj] += rng.normal(0, 0.015, size=(T, nj))
        # Края окна обнуляются у ВСЕХ классов: заполненность окна не должна подсказывать класс
        # (короткие клипы прыжков SkatingVerse против длинных видео на сайте)
        if rng.random() < 0.7:
            xi[:int(rng.integers(0, 8))] = 0
        if rng.random() < 0.7:
            cut = int(rng.integers(0, 15))
            if cut:
                xi[-cut:] = 0
        if rng.random() < 0.3:                   # одна точка пропала (закрыта телом)
            j = int(rng.integers(0, len(learned.JOINTS)))
            xi[:, 2 * j:2 * j + 2] = 0
        out[i] = xi
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--epochs', type=int, default=80)
    ap.add_argument('--rebuild', action='store_true')
    ap.add_argument('--workers', type=int, default=20)
    args = ap.parse_args()
    import torch
    from torch import nn

    if args.rebuild or not CACHE.exists():
        t0 = time.time()
        build(args.workers)
        print(f'набор собран за {time.time() - t0:.0f} с', flush=True)
    d = np.load(CACHE)
    X, yk, yr, grp, air = d['x'].astype(np.float32), d['kind'], d['revs'], d['group'], d['air']
    # Набор собран с более широким окном — берём срез под текущее окно learned.PRE_S/POST_S
    cache_pre = float(d['pre_s']) if 'pre_s' in d else 3.0
    off = int(round((cache_pre - learned.PRE_S) * learned.RATE))
    if X.shape[1] != learned.T_LEN or off:
        X = X[:, :, off:off + learned.T_LEN]
        assert X.shape[2] == learned.T_LEN, 'окно шире собранного набора: запустите с --rebuild'
    print(f'клипов {len(X)}, вход {X.shape[2:]}, полёт найден в {air.mean():.0%}', flush=True)

    rng = np.random.default_rng(0)
    ug = np.unique(grp)
    val_groups = set(rng.choice(ug, size=max(1, int(0.15 * len(ug))), replace=False))
    is_val = np.array([g in val_groups for g in grp])
    tr, va = np.flatnonzero(~is_val), np.flatnonzero(is_val)
    print(f'обучение {len(tr)}, проверка {len(va)} (групп {len(ug) - len(val_groups)}/{len(val_groups)})', flush=True)

    dev = 'cuda' if torch.cuda.is_available() else 'cpu'
    model = make_model(X.shape[-1]).to(dev)
    cnt_k = np.bincount(yk[tr], minlength=len(learned.KINDS7)).astype(float)
    w_k = torch.tensor((cnt_k.sum() / np.maximum(cnt_k, 1)) ** 0.5, dtype=torch.float32, device=dev)
    cnt_r = np.bincount(yr[tr][yr[tr] >= 0], minlength=4).astype(float)
    w_r = torch.tensor((cnt_r.sum() / np.maximum(cnt_r, 1)) ** 0.5, dtype=torch.float32, device=dev)
    ce_k = nn.CrossEntropyLoss(weight=w_k / w_k.mean(), label_smoothing=0.05)
    ce_r = nn.CrossEntropyLoss(weight=w_r / w_r.mean(), label_smoothing=0.05, ignore_index=-1)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=0.05)
    steps = args.epochs * ((len(tr) + 127) // 128)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=2e-3, total_steps=steps, pct_start=0.1)

    def evaluate(idx):
        model.eval()
        pk, pr = [], []
        with torch.no_grad():
            for s in range(0, len(idx), 512):
                b = idx[s:s + 512]
                lk, lr_ = model(torch.tensor(X[b, 0], device=dev))
                pk.append(torch.softmax(lk, 1).cpu().numpy())
                pr.append(torch.softmax(lr_, 1).cpu().numpy())
        return np.concatenate(pk), np.concatenate(pr)

    def scores(idx, pk, pr):
        k_ok = pk.argmax(1) == yk[idx]
        jump = yr[idx] >= 0
        r_ok = pr.argmax(1) == yr[idx]
        return {'kind_acc': float(k_ok.mean()),
                'jump_kind_acc': float(k_ok[jump].mean()),
                'revs_acc': float(r_ok[jump].mean()),
                'jump_full_acc': float((k_ok & r_ok)[jump].mean())}

    best, best_state = -1.0, None
    for ep in range(args.epochs):
        model.train()
        perm = rng.permutation(tr)
        tot = 0.0
        for s in range(0, len(perm), 128):
            b = perm[s:s + 128]
            view = rng.integers(0, 2, size=len(b))           # оригинал или зеркало
            xb = augment(X[b, view], rng)
            xb = torch.tensor(xb, device=dev)
            lk, lr_ = model(xb)
            loss = ce_k(lk, torch.tensor(yk[b], device=dev)) + \
                0.7 * ce_r(lr_, torch.tensor(yr[b], device=dev))
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
            tot += float(loss) * len(b)
        pk, pr = evaluate(va)
        sc = scores(va, pk, pr)
        metric = sc['jump_kind_acc'] + sc['revs_acc']
        if metric > best:
            best, best_state = metric, {k: v.detach().clone() for k, v in model.state_dict().items()}
        if ep % 5 == 0 or ep == args.epochs - 1:
            print(f'эпоха {ep:3d}  loss {tot / len(tr):.3f}  ' +
                  '  '.join(f'{k} {v:.3f}' for k, v in sc.items()), flush=True)

    model.load_state_dict(best_state)
    pk, pr = evaluate(va)
    sc = scores(va, pk, pr)
    K = len(learned.KINDS7)
    conf = np.zeros((K, K), dtype=int)
    for t, p in zip(yk[va], pk.argmax(1)):
        conf[t, p] += 1
    # Точность при уверенности ≥ порога (на сайте ниже порога работают правила)
    by_thr = {}
    jump = yr[va] >= 0
    for thr in (0.5, 0.6, 0.7, 0.8, 0.9):
        sel = jump & (pk.max(1) >= thr)
        by_thr[str(thr)] = {'coverage': round(float(sel.mean() / max(jump.mean(), 1e-9)), 3),
                            'kind_acc': round(float((pk.argmax(1) == yk[va])[sel].mean()) if sel.any() else 0, 3)}
    print('лучшее:', sc)
    print('матрица (строки — правда):', learned.KINDS7)
    print(conf)
    print('по порогу уверенности:', by_thr)

    model.eval().cpu()
    dummy = torch.zeros(1, learned.T_LEN, X.shape[-1])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(model, dummy, str(OUT), input_names=['x'], output_names=['kind', 'revs'],
                      dynamic_axes={'x': {0: 'b'}, 'kind': {0: 'b'}, 'revs': {0: 'b'}},
                      opset_version=17, dynamo=False)
    info = {'name': 'skatingverse-tcn-v2', 'dataset': 'SkatingVerse (FG 2024), train split',
            'trained': date.today().isoformat(), 'clips': int(len(X)), 'val_clips': int(len(va)),
            'kinds': list(learned.KINDS7), 'rate_hz': learned.RATE, 'pre_s': learned.PRE_S,
            'post_s': learned.POST_S, 'channels': int(X.shape[-1]),
            'val': {k: round(v, 4) for k, v in sc.items()}, 'confusion': conf.tolist(),
            'by_confidence': by_thr}
    OUT.with_suffix('.json').write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')
    print('сохранено', OUT)


if __name__ == '__main__':
    main()
