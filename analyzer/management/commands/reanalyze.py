"""Пересчитать модель №2 по сохранённым позам (без повторного замедления и поиска позы).

    python manage.py reanalyze            # все видео с сохранённой позой
    python manage.py reanalyze 1 3        # только указанные
    python manage.py reanalyze --render   # заодно перерисовать видео со скелетом

Нужно после обновления правил анализа: старые попытки получают разбор по фазам,
распознавание прыжка и т.д. Ручные отметки и заметки не трогаются.
"""
from django.core.management.base import BaseCommand

from analyzer.models import JumpReport, Video
from analyzer.services import skeleton
from analyzer.services.assessment.base import JumpContext, PoseSequence
from analyzer.services.assessment.cleanup import fix_left_right
from analyzer.services.pipeline import _media_path, get_assessor, save_report


class Command(BaseCommand):
    help = 'Пересчитать отчёты по сохранённым позам'

    def add_arguments(self, parser):
        parser.add_argument('ids', nargs='*', type=int)
        parser.add_argument('--render', action='store_true', help='перерисовать видео со скелетом')

    def handle(self, *args, ids=None, render=False, **opts):
        qs = Video.objects.exclude(pose_data='')
        if ids:
            qs = qs.filter(pk__in=ids)
        assessor = get_assessor()
        for video in qs:
            pose = PoseSequence.load(video.pose_data.path)
            pose, lr = fix_left_right(pose)
            ctx = JumpContext(video.declared_jump or '', video.rotation_direction or 'auto')
            assessment = assessor.assess(pose, ctx)
            old = JumpReport.objects.filter(video=video).first()
            info = dict(old.models_info) if old else {}
            for r in JumpReport.objects.filter(video=video):
                r.delete()
            report = save_report(video, assessment, {**info, 'assessor': assessor.name})
            if render and video.slowed:
                skeleton.render_skeleton_video(video.slowed.path, pose, assessment,
                                               _media_path(video.skeleton.name or
                                                           f'videos/skeleton/{video.pk}_skeleton.mp4'))
            self.stdout.write(f'{video.pk}: {report.recognized_jump or "—"} {report.verdict} '
                              f'{report.total} (L/R исправлено кадров: {lr.frames_fixed})')
