"""Визуализация на Matplotlib: скелет поверх замедленного видео и графики отчёта.

Видео со скелетом — БЕЗ текста (оно одно на все языки): время, фаза и ошибки
показываются HTML-оверлеем поверх плеера на языке посетителя.
Графики (PNG) рендерятся для каждого языка отдельно и кэшируются (pipeline.chart_path).
Цвета едины для видео и графиков: левая сторона — синяя, правая — оранжевая.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import matplotlib

matplotlib.use('Agg')
import matplotlib.colors  # noqa: E402
import matplotlib.patches  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from . import scoring  # noqa: E402
from .assessment import skeleton30  # noqa: E402
from .assessment.base import L_HIP, R_HIP, Assessment, PoseSequence  # noqa: E402
from .ffmpeg import RawVideoWriter  # noqa: E402

# Палитра (dataviz reference palette): слоты 1–3 + статусный «критический»
LEFT = '#338ced'
RIGHT = '#e76624'
CENTER = '#ffffff'
HIP = '#00b894'
CRITICAL = '#ec4647'
INK, INK_2, GRID = '#191919', '#666666', '#e6e6e6'
SIDE_COLOR = {'L': LEFT, 'R': RIGHT, 'C': CENTER}
MIN_VISIBILITY = 0.3

# Шрифты с глифами CJK (китайский/японский/корейский) — подключаются как запасные
CJK_FONT_CANDIDATES = ['Microsoft YaHei', 'Yu Gothic', 'Meiryo', 'Malgun Gothic', 'SimHei',
                       'Noto Sans CJK SC', 'Noto Sans CJK JP', 'Noto Sans CJK KR',
                       'Noto Sans SC', 'WenQuanYi Zen Hei', 'PingFang SC', 'Hiragino Sans',
                       'Apple SD Gothic Neo']


@lru_cache(maxsize=1)
def font_family() -> list[str]:
    installed = {f.name for f in font_manager.fontManager.ttflist}
    return ['DejaVu Sans'] + [name for name in CJK_FONT_CANDIDATES if name in installed]


def render_skeleton_video(video_path: str | Path, pose: PoseSequence, assessment: Assessment,
                          dst: str | Path, progress=None) -> None:
    """Замедленное видео + конечности спортсмена + траектория таза (без текста)."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f'Не удалось открыть видео: {video_path}')
    w, h = pose.width, pose.height
    dpi = 100
    fig = Figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_axis_off()
    ax.set_xlim(0, w)
    ax.set_ylim(h, 0)

    ok, frame = cap.read()
    if not ok:
        raise RuntimeError('В видео нет кадров')
    img = ax.imshow(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), extent=(0, w, h, 0),
                    interpolation='nearest', zorder=0)
    lw = max(2.0, min(w, h) / 160)
    # Тёмная «подложка» под костями — скелет читается и на светлом льду
    halo = LineCollection([], colors='#000000', linewidths=lw + 2.5, alpha=0.55,
                          capstyle='round', zorder=2)
    bones = LineCollection([], linewidths=lw, capstyle='round', zorder=3)
    ax.add_collection(halo)
    ax.add_collection(bones)
    joints = ax.scatter([], [], s=(lw * 2.2) ** 2, c=[], edgecolors='#000000',
                        linewidths=1, zorder=4)
    trail, = ax.plot([], [], color=HIP, lw=lw * 0.8, alpha=0.9, zorder=1)
    # Красная рамка кадра во время ошибки — единственная «надпись» в видео, без текста
    alert = matplotlib.patches.Rectangle((0, 0), 1, 1, transform=ax.transAxes, fill=False,
                                         ec=CRITICAL, lw=max(4, lw * 2.5), zorder=5, visible=False)
    ax.add_patch(alert)

    # Скелет «вариант А»: 30 точек (голова, шея, плечи, пояс, таз, бёдра, голени, руки) + стопы
    sk = skeleton30.build(pose.keypoints)
    bones_def = skeleton30.BONES
    bone_colors = [SIDE_COLOR[s] for _, _, s in bones_def]
    used = list(range(skeleton30.NUM_POINTS))
    joint_colors = np.array([matplotlib.colors.to_rgba(SIDE_COLOR[s]) for s in skeleton30.SIDES])
    derived = np.array([name in skeleton30.DERIVED for name, _ in skeleton30.POINTS])
    hip_track = (pose.keypoints[:, L_HIP, :2] + pose.keypoints[:, R_HIP, :2]) / 2
    trail_len = max(2, int(0.35 / pose.real_dt))
    errors = [(e.start, e.end) for e in assessment.errors if e.code != 'aborted']

    total = pose.n_frames
    with RawVideoWriter(dst, w, h, pose.fps) as out:
        i = 0
        while ok and i < total:
            img.set_data(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            kp = sk[i]
            segs, cols = [], []
            if np.isfinite(kp[0, 0]):
                for (a, b, _), col in zip(bones_def, bone_colors):
                    if kp[a, 3] >= MIN_VISIBILITY and kp[b, 3] >= MIN_VISIBILITY:
                        segs.append(kp[[a, b], :2])
                        cols.append(col)
                mask = kp[:, 3] >= MIN_VISIBILITY
                joints.set_offsets(kp[mask, :2] if mask.any() else np.empty((0, 2)))
                joints.set_facecolors(joint_colors[mask])
                joints.set_sizes(np.where(derived[mask], (lw * 1.6) ** 2, (lw * 2.2) ** 2))
            else:
                joints.set_offsets(np.empty((0, 2)))
            bones.set_segments(segs)
            bones.set_colors(cols)
            halo.set_segments(segs)
            tr = hip_track[max(0, i - trail_len):i + 1]
            tr = tr[np.isfinite(tr).all(axis=1)]
            trail.set_data(tr[:, 0], tr[:, 1]) if len(tr) else trail.set_data([], [])
            t_real = i * pose.real_dt
            alert.set_visible(any(s <= t_real <= e for s, e in errors))

            canvas.draw()
            rgb = np.asarray(canvas.buffer_rgba())[:h, :w, :3]
            if rgb.shape[:2] != (h, w):  # округление размера фигуры
                rgb = cv2.resize(rgb, (w, h))
            out.write(np.ascontiguousarray(rgb))
            i += 1
            if progress and i % 15 == 0:
                progress(i / total)
            ok, frame = cap.read()
    cap.release()


def _style(ax, ylabel: str):
    ax.set_ylabel(ylabel, color=INK_2, fontsize=9)
    ax.grid(axis='y', color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    for side in ('left', 'bottom'):
        ax.spines[side].set_color('#bdbdbd')
    ax.tick_params(colors=INK_2, labelsize=8)


def render_charts(report, dst: str | Path) -> None:
    """Три графика с общей осью времени (реальное время): высоты, наклон оси, вращение.

    Подписи — на активном языке (gettext), ошибки подписаны текстом, а не только цветом.
    """
    from django.utils.translation import gettext as _

    from .assessment.knowledge import ERRORS

    s = report.series
    if not s.get('t'):
        return
    t = np.array(s['t'])
    with matplotlib.rc_context({'font.family': font_family()}):
        fig = Figure(figsize=(9, 7.2), dpi=110)
        FigureCanvasAgg(fig)
        axes = fig.subplots(3, 1, sharex=True, gridspec_kw={'hspace': 0.38})
        fig.patch.set_facecolor('white')

        air = report.phases.get('air')
        errors = [e for e in report.errors.all() if e.code in ERRORS and e.code != 'aborted']
        for ax in axes:
            if air:
                ax.axvspan(*air, color='#257de0', alpha=0.08, lw=0)
            for e in errors:
                ax.axvspan(e.start_time, e.end_time, color=CRITICAL, alpha=0.12, lw=0)

        a0 = axes[0]
        for key, color, label in (('hip_elev', HIP, _('hips')),
                                  ('foot_elev_l', LEFT, _('left foot')),
                                  ('foot_elev_r', RIGHT, _('right foot'))):
            a0.plot(t, s[key], color=color, lw=2, label=label)
        a0.legend(loc='upper left', frameon=False, fontsize=8, ncols=3)
        a0.set_title(_('Height above the ice (fraction of body height in frame)'), loc='left',
                     fontsize=10, color=INK)
        _style(a0, _('height'))

        a1 = axes[1]
        a1.plot(t, s['tilt'], color='#257de0', lw=2)
        a1.set_title(_('Body axis tilt from vertical, °'), loc='left', fontsize=10, color=INK)
        _style(a1, _('degrees'))

        a2 = axes[2]
        rot = np.array(s['rotation'], dtype=float)
        if report.takeoff_time is not None:
            i0 = min(int(np.searchsorted(t, report.takeoff_time)), len(rot) - 1)
            rot = np.abs(rot - rot[i0]) / 360
            rot[:i0] = np.nan  # до отрыва вращение «с момента отрыва» не определено
        else:
            rot = np.abs(rot) / 360
        a2.plot(t, rot, color='#257de0', lw=2)
        target = report.recognized_jump or report.declared_jump
        if target:
            need = scoring.revolutions(target)
            a2.axhline(need, color=INK_2, lw=1, ls='--')
            a2.text(t[-1], need, ' ' + _('%(jump)s: %(rev)s rev.') % {
                'jump': target, 'rev': f'{need:g}'}, va='bottom', ha='right', fontsize=8, color=INK_2)
        # Элементы без оценки — серые полосы с подписью
        from .assessment.knowledge import ELEMENTS
        for el in report.elements or []:
            for ax in axes:
                ax.axvspan(el['start'], el['end'], color='#9aa5b1', alpha=0.15, lw=0)
            axes[1].annotate(str(ELEMENTS.get(el['code'], el['code'])), xy=(el['start'], 1),
                             xycoords=('data', 'axes fraction'), xytext=(2, -2),
                             textcoords='offset points', va='top', fontsize=7.5, color=INK_2)
        a2.set_title(_('Rotation since take-off, revolutions'), loc='left', fontsize=10, color=INK)
        _style(a2, _('revolutions'))
        a2.set_xlabel(_('time, s (real time)'), color=INK_2, fontsize=9)

        for e in errors:
            a0.annotate(str(ERRORS[e.code].title), xy=(e.start_time, 1),
                        xycoords=('data', 'axes fraction'), xytext=(2, -2),
                        textcoords='offset points', va='top', fontsize=7.5, color=CRITICAL)
        if air:
            a2.annotate(_('flight'), xy=(air[0], 1), xycoords=('data', 'axes fraction'),
                        xytext=(2, -2), textcoords='offset points', va='top', fontsize=7.5,
                        color='#257de0')
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(dst, bbox_inches='tight')
