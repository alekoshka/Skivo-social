"""Тесты: скоринг ISU, FFmpeg-замедление, модель №2 на синтетических позах, веб-страницы."""
import os
import shutil
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

import numpy as np
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Athlete, CoachNote, JumpReport, Observation, Video
from . import geo
from .services import ffmpeg, pipeline, scoring, slowmo
from .services.assessment.base import JumpContext, PoseSequence
from .services.assessment.rule_based import RuleBasedAssessor

D = Decimal


def unittest_skip_without_geoip():
    from unittest import skipUnless

    from django.conf import settings
    return skipUnless(Path(settings.GEOIP_DATABASE).exists(), 'нет базы GeoIP')


def unittest_skip_without_gpu_tests():
    from unittest import skipUnless
    return skipUnless(os.environ.get('FJA_GPU_TESTS'), 'GPU-тесты: FJA_GPU_TESTS=1')


class ScoringTests(TestCase):
    def test_clean_jump_gets_base_value(self):
        line = scoring.score_element('3Lz', '3Lz', None, [], fall=False)
        self.assertEqual(line.total, D('5.90'))

    def test_fall_is_goe_minus_5_and_deduction(self):
        line = scoring.score_element('3Lz', '3Lz', None, [-3], fall=True)
        self.assertEqual(line.goe, -5)
        self.assertEqual(line.total, D('5.90') - D('2.95') - D('1.00'))
        self.assertIn('F', line.marks)

    def test_underrotated_is_80_percent(self):
        line = scoring.score_element('3F', '3F', '<', [-2], fall=False)
        self.assertEqual(line.base_value, D('4.24'))
        self.assertEqual(line.total, D('4.24') - D('0.85'))

    def test_downgrade_counts_lower_jump(self):
        line = scoring.score_element('3Lz', '3Lz', '<<', [-3], fall=False)
        self.assertEqual(line.base_value, D('2.10'))

    def test_aborted_is_zero(self):
        self.assertEqual(scoring.score_element('2A', None, None, [], False).total, D('0'))

    def test_axel_revolutions(self):
        self.assertEqual(scoring.revolutions('3A'), 3.5)
        self.assertEqual(scoring.lower_jump('1Lz'), None)


LEFT_FOOT = (25, 27, 29, 31)    # колено, лодыжка, пятка, носок
RIGHT_FOOT = (26, 28, 30, 32)


def synthetic_jump(revs=3.0, fall=False, two_foot=False, fps=30.0, slowmo=4.0,
                   duration=3.5, t_off=1.5, air=0.6, entry='toe_left', turn=False,
                   speed=150.0, spin=None, spread=None, steps=None, ice_turn=0.0) -> PoseSequence:
    """Синтетический скелет (рост ≈ 200 px, вращение против часовой).

    entry — заход: toe_left (тулуп), toe_right (флип/лутц), edge_left (сальхов),
            edge_right (риттбергер), forward (аксель); turn — разворот перед толчком (флип).
    Едет вправо (+x) со скоростью speed px/с; спиной — грудь смотрит влево.
    spin=(t0, t1, об/с); spread=(t0, t1, 'eagle'|'bauer'); steps=(t0, t1) — частые повороты.
    """
    dt = 1 / (fps * slowmo)
    n = int(duration / dt)
    kp = np.zeros((n, 33, 4), dtype=np.float32)
    kp[..., 3] = 1.0
    base = {0: (300, 570), 11: (280, 600), 12: (320, 600), 13: (262, 650), 14: (338, 650),
            15: (255, 690), 16: (345, 690), 23: (285, 690), 24: (315, 690), 25: (288, 745),
            26: (312, 745), 27: (290, 800), 28: (310, 800), 29: (288, 805), 30: (312, 805),
            31: (296, 806), 32: (304, 806)}
    t_land = t_off + air
    backward = entry != 'forward'
    theta0 = np.pi / 2 if backward else -np.pi / 2     # грудь влево (спиной) / вправо (лицом)
    skating_left = entry in ('toe_right', 'edge_left', 'forward')
    free_foot = RIGHT_FOOT if skating_left else LEFT_FOOT
    toe = entry.startswith('toe')
    for i in range(n):
        t = i * dt
        pts = {j: np.array(p, dtype=float) for j, p in base.items()}
        z = {j: 0.0 for j in base}
        theta = theta0
        if turn and t < t_off - 0.6:
            theta = theta0 - np.pi * np.clip((t - (t_off - 1.1)) / 0.5, 0, 1) + np.pi
        theta += 2 * np.pi * revs * np.clip((t - t_off) / air, 0, 1)
        theta += np.radians(ice_turn) * np.clip((t - t_land) / 0.3, 0, 1)   # доворот на льду
        if spin and spin[0] <= t <= spin[1]:
            theta += 2 * np.pi * spin[2] * (t - spin[0])
        if steps and steps[0] <= t <= steps[1]:
            theta += np.radians(120) * np.sign(np.sin(2 * np.pi * (t - steps[0]) / 0.8))
        for (lj, rj, half) in ((11, 12, 20), (23, 24, 15)):
            pts[lj][0], z[lj] = 300 - half * np.cos(theta), -half * np.sin(theta)
            pts[rj][0], z[rj] = 300 + half * np.cos(theta), half * np.sin(theta)

        if spread and spread[0] <= t <= spread[1]:
            for j, dx in ((25, -55), (27, -70), (29, -72), (31, -75),
                          (26, 55), (28, 70), (30, 72), (32, 75)):
                pts[j][0] = 300 + dx
            if spread[2] == 'bauer':
                pts[25][:] = (230, 730)        # левое колено согнуто (~125°)
                pts[27][:] = (230, 800)
        elif t < t_off and not spin and not steps:
            # заход: свободная нога поднята, перед зубцовым толчком ставится на лёд сзади
            if toe and t >= t_off - 0.3:
                for j in free_foot[1:]:
                    pts[j][0] -= 80
            elif t >= t_off - 1.3:
                for j in free_foot:
                    pts[j][1] -= 50
        if t_off <= t <= t_land:
            h = 100 * (1 - ((t - t_off - air / 2) / (air / 2)) ** 2)
            pts[15][:] = (295, 620)
            pts[16][:] = (305, 620)
            for j in pts:
                pts[j][1] -= h
        elif t > t_land:
            # опорная правая нога согнута, свободная левая отведена назад-вверх
            pts[26][0] = 335
            if not two_foot:
                pts[25][:] = (265, 735)
                pts[27][:] = (220, 740)
                pts[29][:] = (215, 742)
                pts[31][:] = (210, 745)
            if fall and t > t_land + 0.2:
                for j in pts:
                    pts[j][1] = 790 if j not in (27, 28, 29, 30, 31, 32) else 805
                    pts[j][0] += (800 - base[j][1]) if j in (0, 11, 12) else 0
        shift = speed * t
        for j, p in pts.items():
            kp[i, j, :3] = (p[0] + shift, p[1], z[j])
    return PoseSequence(keypoints=kp, camera=np.zeros((n, 2), np.float32), fps=fps,
                        width=1600, height=960, slowmo=slowmo, model_name='synthetic')


class RuleBasedAssessorTests(TestCase):
    def test_clean_triple_is_perfect(self):
        res = RuleBasedAssessor().assess(synthetic_jump(revs=3.05), JumpContext('3T', 'ccw'))
        self.assertTrue(res.jump_detected)
        self.assertAlmostEqual(res.landing_time - res.takeoff_time, 0.6, delta=0.06)
        self.assertGreater(res.rotation_confidence, 0.8)
        self.assertEqual(res.metrics['landing_foot'], 'R')
        self.assertEqual([e.code for e in res.errors], [])
        self.assertTrue(res.perfect)

    def test_underrotation_detected(self):
        res = RuleBasedAssessor().assess(synthetic_jump(revs=2.6), JumpContext('3T', 'ccw'))
        self.assertEqual(res.rotation_mark, '<')
        self.assertIn('under', [e.code for e in res.errors])

    def test_popped_triple_counts_as_double(self):
        res = RuleBasedAssessor().assess(synthetic_jump(revs=2.0), JumpContext('3T', 'ccw'))
        self.assertEqual(res.executed_jump, '2T')
        self.assertIn('popped', [e.code for e in res.errors])

    def test_wrong_foot_for_clockwise_skater(self):
        res = RuleBasedAssessor().assess(synthetic_jump(), JumpContext('3T', 'cw'))
        self.assertIn('wrong_foot', [e.code for e in res.errors])

    def test_fall_detected(self):
        res = RuleBasedAssessor().assess(synthetic_jump(fall=True), JumpContext('3T', 'ccw'))
        self.assertIn('fall', [e.code for e in res.errors])
        self.assertFalse(res.perfect)

    def test_two_foot_landing(self):
        res = RuleBasedAssessor().assess(synthetic_jump(two_foot=True), JumpContext('3T', 'ccw'))
        self.assertIn('two_foot', [e.code for e in res.errors])

    def test_no_jump(self):
        res = RuleBasedAssessor().assess(synthetic_jump(revs=0, air=0.001, t_off=99),
                                         JumpContext('2A', 'ccw'))
        self.assertFalse(res.jump_detected)
        self.assertIn('aborted', [e.code for e in res.errors])
        # прыжок не заявлен и его нет — не ошибка, просто «прыжков нет»
        res = RuleBasedAssessor().assess(synthetic_jump(revs=0, air=0.001, t_off=99),
                                         JumpContext('', 'ccw'))
        self.assertEqual(res.errors, [])


class RecognitionTests(TestCase):
    """Тип прыжка по заходу и толчку: рёберные (S, Lo, A) и зубцовые (T, F, Lz)."""
    CASES = {
        'toe_left': ('T', False),
        'toe_right': ('Lz', False),
        'edge_left': ('S', False),
        'edge_right': ('Lo', False),
        'forward': ('A', False),
    }

    def _assess(self, **kw):
        return RuleBasedAssessor().assess(synthetic_jump(**kw), JumpContext('', 'ccw'))

    def test_each_jump_kind(self):
        for entry, (kind, turn) in self.CASES.items():
            revs = 3.5 if kind == 'A' else 3.05
            res = self._assess(entry=entry, turn=turn, revs=revs)
            self.assertEqual(res.recognized_kind, kind, entry)
            self.assertEqual(res.target_jump, f'3{kind}', entry)

    def test_flip_has_turn_on_entry(self):
        res = self._assess(entry='toe_right', turn=True)
        self.assertEqual(res.recognized_kind, 'F')
        self.assertIn('rec_turn_entry', [n.code for n in res.recognition])

    def test_base_value_from_recognised_jump(self):
        video = Video(declared_jump='', rotation_direction='ccw')
        res = self._assess(entry='forward', revs=2.5)
        self.assertEqual(res.target_jump, '2A')
        line = scoring.score_element(res.target_jump, res.executed_jump, res.rotation_mark, [], False)
        self.assertEqual(line.base_value, D('3.30'))

    def test_declared_mismatch_is_reported(self):
        res = RuleBasedAssessor().assess(synthetic_jump(entry='edge_left'), JumpContext('3Lz', 'ccw'))
        self.assertEqual(res.recognized_kind, 'S')
        self.assertIn('kind_mismatch', [n.code for n in res.warnings])

    def test_user_base_values(self):
        expected = {'A': ('1.10', '3.30', '8.00', '12.50'), 'Lz': ('0.60', '2.10', '5.90', '11.50'),
                    'S': ('0.40', '1.30', '4.20', '9.50'), 'Lo': ('0.50', '1.70', '4.90', '10.50'),
                    'T': ('0.40', '1.30', '4.20', '9.50')}
        for kind, values in expected.items():
            for n, v in enumerate(values, 1):
                self.assertEqual(scoring.BASE_VALUES[f'{n}{kind}'], D(v), f'{n}{kind}')


class ElementTests(TestCase):
    """Вращения, кораблик, бауэр, дорожка — только интервалы, без оценки."""
    def _elements(self, **kw):
        res = RuleBasedAssessor().assess(
            synthetic_jump(revs=0, air=0.001, t_off=99, speed=0, duration=5.0, **kw),
            JumpContext('', 'ccw'))
        self.assertEqual(res.errors, [])     # элементы не оцениваются
        return res.elements

    def test_spin(self):
        els = self._elements(spin=(1.0, 3.0, 2.0))
        self.assertEqual([e['code'] for e in els], ['spin'])
        self.assertAlmostEqual(els[0]['start'], 1.0, delta=0.3)
        self.assertAlmostEqual(els[0]['end'], 3.0, delta=0.3)

    def test_spread_eagle_and_ina_bauer(self):
        self.assertEqual([e['code'] for e in self._elements(spread=(1.0, 2.5, 'eagle'))],
                         ['spread_eagle'])
        self.assertEqual([e['code'] for e in self._elements(spread=(1.0, 2.5, 'bauer'))],
                         ['ina_bauer'])

    def test_step_sequence(self):
        els = self._elements(steps=(0.5, 4.5))
        self.assertIn('step_sequence', [e['code'] for e in els])


def make_test_video(path: Path, seconds=1, fps=30):
    subprocess.run([ffmpeg.ffmpeg_binary(), '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                    f'testsrc=size=320x240:rate={fps}:duration={seconds}', '-pix_fmt', 'yuv420p',
                    str(path)], check=True)


class FFmpegTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / 'src.mp4'
        make_test_video(self.src)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_slow_down_keeps_fps_and_stretches_time(self):
        for mode in ('duplicate', 'blend'):
            info = ffmpeg.slow_down(self.src, self.tmp / f'{mode}.mp4', 4, mode)
            self.assertAlmostEqual(info.fps, 30, delta=0.1)
            self.assertAlmostEqual(info.duration, 4.0, delta=0.05)

    def test_filter_chain(self):
        self.assertIn('minterpolate', ffmpeg.slow_motion_filter(4, 30, 'mci'))
        with self.assertRaises(ValueError):
            ffmpeg.slow_motion_filter(1, 30)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
def _verified_user(username='verified'):
    from datetime import date
    from django.contrib.auth.models import User
    from django.core.cache import cache
    from django.utils import timezone
    from profiles.models import Profile
    cache.clear()
    user = User.objects.create_user(username, password='test-password-123')
    Profile.objects.filter(user=user).update(birth_date=date(1995, 1, 1), age_verified_at=timezone.now(),
                                             onboarding='done')
    return User.objects.get(pk=user.pk)


class WebTests(TestCase):
    def setUp(self):
        self.user = _verified_user()
        self.client.force_login(self.user)

    def _video(self):
        return Video.objects.create(title='Тест', declared_jump='3T', owner=self.user,
                                    original=SimpleUploadedFile('a.mp4', b'0'))

    def test_list_and_upload(self):
        self.assertEqual(self.client.get(reverse('analyzer:list')).status_code, 200)
        with mock.patch.object(pipeline, 'start_processing') as start, mock.patch.object(ffmpeg, 'probe', return_value=mock.Mock(fps=30, frame_count=30, width=320, height=240, duration=1.0)):
            r = self.client.post(reverse('analyzer:list'), {
                'title': 'Прыжок', 'declared_jump': '2A', 'rotation_direction': 'ccw',
                'slowmo_factor': 4, 'interpolation': 'mci',
                'visibility': 'private', 'authorized_video': 'on',
                'original': SimpleUploadedFile('jump.mp4', b'\x00\x00\x00\x18ftypisom', content_type='video/mp4'),
            })
        self.assertEqual(r.status_code, 302)
        start.assert_called_once()

    def test_detail_with_report_and_errors(self):
        video = self._video()
        video.slowed.name = 'videos/slowed/x.mp4'
        video.duration = 3.0
        video.status = Video.Status.DONE
        video.save()
        res = RuleBasedAssessor().assess(synthetic_jump(fall=True), JumpContext('3T', 'ccw'))
        report = pipeline.save_report(video, res, {'pose': 'synthetic', 'assessor': 'rule'})
        self.assertEqual(report.verdict, JumpReport.Verdict.FALL)
        self.assertLess(report.total, D('4.20'))
        page = self.client.get(reverse('analyzer:detail', args=[video.pk]))
        self.assertContains(page, 'Fall')
        self.assertContains(page, 'Show in slow motion')
        self.assertContains(page, 'What to do')
        # тот же отчёт — по-русски (тексты собираются из кодов при показе)
        self.client.cookies['django_language'] = 'ru'
        page = self.client.get(reverse('analyzer:detail', args=[video.pk]))
        self.assertContains(page, 'Падение')
        self.assertContains(page, 'Показать в замедлении')
        chart = self.client.get(reverse('analyzer:chart', args=[video.pk]))
        self.assertEqual(chart['Content-Type'], 'image/png')

    def test_status_json(self):
        video = self._video()
        data = self.client.get(reverse('analyzer:status', args=[video.pk])).json()
        self.assertEqual(data['status'], 'uploaded')

    def test_delete(self):
        video = self._video()
        self.client.post(reverse('analyzer:delete', args=[video.pk]))
        self.assertFalse(Video.objects.exists())


class GeoLanguageTests(TestCase):
    def test_country_mapping(self):
        cases = {'FR': 'fr', 'DE': 'de', 'IT': 'it', 'KR': 'ko', 'JP': 'ja', 'CN': 'zh-hans',
                 'KZ': 'kk', 'RU': 'ru', 'BY': 'ru', 'UZ': 'ru', 'AM': 'ru', 'US': 'en',
                 'GB': 'en', 'UA': 'en', 'BR': 'en', None: 'en'}
        for country, lang in cases.items():
            self.assertEqual(geo.language_for_country(country), lang, country)

    def test_private_ip_has_no_country(self):
        self.assertIsNone(geo.country_for_ip('127.0.0.1'))
        self.assertIsNone(geo.country_for_ip('192.168.1.5'))
        self.assertIsNone(geo.country_for_ip('not-an-ip'))

    def _lang(self, **kwargs):
        return self.client.get(reverse('analyzer:list'), **kwargs)['Content-Language']

    def test_middleware_uses_ip_country(self):
        with mock.patch('analyzer.middleware.country_for_ip', return_value='KZ'):
            self.assertEqual(self._lang(), 'kk')
        with mock.patch('analyzer.middleware.country_for_ip', return_value='JP'):
            self.assertEqual(self._lang(), 'ja')
        with mock.patch('analyzer.middleware.country_for_ip', return_value='US'):
            self.assertEqual(self._lang(), 'en')
        self.assertEqual(self._lang(), 'en')  # 127.0.0.1 → английский

    def test_explicit_choice_beats_ip(self):
        self.client.cookies['django_language'] = 'de'
        with mock.patch('analyzer.middleware.country_for_ip', return_value='FR'):
            self.assertEqual(self._lang(), 'de')

    def test_accept_language_is_ignored(self):
        self.assertEqual(self._lang(HTTP_ACCEPT_LANGUAGE='ru'), 'en')

    def test_language_switcher(self):
        r = self.client.post(reverse('set_language'), {'language': 'ko', 'next': '/'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self._lang(), 'ko')

    @unittest_skip_without_geoip()
    def test_real_database_lookup(self):
        self.assertEqual(geo.country_for_ip('8.8.8.8'), 'US')


class TranslationTests(TestCase):
    """Все языки сайта загружаются и переводят ключевые строки."""
    def test_all_languages_translate(self):
        from django.conf import settings
        from django.utils import translation
        for code, _name in settings.LANGUAGES:
            if code == 'en':
                continue
            with translation.override(code):
                self.assertNotEqual(translation.gettext('Show in slow motion'),
                                    'Show in slow motion', code)
                self.assertNotEqual(str(scoring.jump_label('3Lz')), '3Lz — Triple Lutz', code)


class TranslationCompletenessTests(TestCase):
    def test_every_string_is_translated(self):
        """Новая строка без перевода роняет тест: python manage.py update_translations"""
        from io import StringIO

        from django.core.management import call_command
        call_command('update_translations', check=True, stdout=StringIO())


class SlowmoEngineTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / 'src.mp4'
        make_test_video(self.src)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_falls_back_to_cpu_without_rife(self):
        from django.conf import settings
        conf = {**settings.ANALYZER, 'RIFE_BINARY': self.tmp / 'missing.exe'}
        with override_settings(ANALYZER=conf):
            res = slowmo.slow_down(self.src, self.tmp / 'out.mp4', 2, 'rife')
        self.assertEqual(res.engine, 'mci')
        self.assertTrue(res.fallback_reason)
        self.assertAlmostEqual(res.info.duration, 2.0, delta=0.05)

    @unittest_skip_without_gpu_tests()
    def test_rife_on_gpu(self):
        """Реальный запуск RIFE: FJA_GPU_TESTS=1 python manage.py test analyzer"""
        res = slowmo.slow_down(self.src, self.tmp / 'rife.mp4', 4, 'rife')
        self.assertEqual(res.engine, 'rife')
        self.assertAlmostEqual(res.info.duration, 4.0, delta=0.05)



# ------------------------------------------------------------------ скелет и «бантик»
class SkeletonAndCleanupTests(TestCase):
    def test_skeleton_30_points_plus_feet(self):
        from .services.assessment import skeleton30
        sk = skeleton30.build(synthetic_jump().keypoints)
        self.assertEqual(sk.shape[1], 34)
        counts = {'head': 4, 'neck': 4}
        names = [n for n, _ in skeleton30.POINTS]
        self.assertEqual(sum(n in ('crown', 'nose', 'ear_l', 'ear_r') for n in names), counts['head'])
        self.assertEqual(sum(n.startswith('neck') for n in names), counts['neck'])
        self.assertEqual(sum(n.startswith(('elbow', 'wrist', 'thumb', 'index')) for n in names), 8)
        self.assertFalse(np.isnan(sk[:, :, :2]).any())

    def test_bowtie_swaps_are_fixed(self):
        from dataclasses import replace

        from .services.assessment import cleanup
        pose = synthetic_jump()
        bad = pose.keypoints.copy()
        for i in range(100, 110):
            bad[i] = cleanup._swap(bad[i], cleanup.LOWER_PAIRS)
        for i in range(300, 304):                     # выезд: ноги разведены
            bad[i] = cleanup._swap(bad[i], cleanup.FOOT_PAIRS)
        fixed, rep = cleanup.fix_left_right(replace(pose, keypoints=bad))
        self.assertGreaterEqual(rep.frames_fixed, 14)
        self.assertTrue(np.allclose(fixed.keypoints, pose.keypoints))

    def test_direction_detected_from_rotation(self):
        res = RuleBasedAssessor().assess(synthetic_jump(), JumpContext('', 'auto'))
        self.assertEqual(res.rotation_direction, 'ccw')

    def test_phases_in_source_frames(self):
        res = RuleBasedAssessor().assess(synthetic_jump(air=0.6), JumpContext('3T', 'ccw'))
        fl = res.metrics['phases']['flight']
        self.assertAlmostEqual(fl['air_frames'], 18, delta=2)          # 0.6 с × 30 fps
        self.assertAlmostEqual(fl['air_time_s'], fl['air_frames'] / 30, places=3)
        self.assertEqual(res.metrics['phases']['undetermined']['takeoff.edge'], 'pose_only')


# ------------------------------------------------------------------ наблюдения
def _attempt(i, tuck_s, poor=False, fps=30.0, verdict_ok=False):
    from .services.assessment.observations import Attempt
    phases = {'fps': fps, 'flight': {'tuck_s': tuck_s, 'tuck_frames': round(tuck_s * fps),
                                     'air_time_s': 0.6, 'first_air_frame': 30},
              'landing': {'contact_frame': 48}, 'undetermined': {}}
    manual = {'flight.tuck_timing': {'state': 'poor', 'reason': 'blur'}} if poor else {}
    return Attempt(id=i, phases=phases, fps=fps, manual=manual)


class ObservationTests(TestCase):
    def test_late_tuck_vs_selected_successful_attempt(self):
        from .services.assessment.observations import evaluate
        ref = _attempt(1, 5 / 30)
        res = {r.key: r for r in evaluate(_attempt(2, 8 / 30), [ref])}
        tuck = res['flight.tuck_timing']
        self.assertEqual((tuck.state, tuck.flagged, tuck.source, tuck.n_refs), ('evaluated', True, 'compare', 1))
        self.assertTrue(tuck.same_fps)
        self.assertAlmostEqual(tuck.time_s, (30 + 8) / 30, places=2)   # «Показать момент»

    def test_frames_only_for_same_fps(self):
        from .services.assessment.observations import evaluate
        res = {r.key: r for r in evaluate(_attempt(2, 0.27, fps=25), [_attempt(1, 0.17, fps=30)])}
        self.assertFalse(res['flight.tuck_timing'].same_fps)
        self.assertTrue(res['flight.tuck_timing'].flagged)              # сравнили по времени

    def test_poorly_visible_excluded_only_for_its_parameter(self):
        from .services.assessment.observations import evaluate, repeats
        ref = _attempt(100, 0.15)
        atts = [_attempt(i, 0.3, poor=(i == 1)) for i in range(1, 5)]
        rows = [(a, evaluate(a, [ref])) for a in atts]
        rep = {s['key']: s for s in repeats(rows)['repeating']}
        self.assertEqual(rep['flight.tuck_timing']['evaluated'], 3)    # «плохо видно» — не в счёт
        self.assertEqual(rep['flight.tuck_timing']['flagged'], 3)
        r1 = {r.key: r for r in rows[0][1]}
        self.assertEqual(r1['flight.tuck_timing'].state, 'poor')
        self.assertEqual(r1['flight.air_time'].state, 'evaluated')       # другой параметр — как обычно

    def test_no_universal_knee_norm_without_references(self):
        from .services.assessment.observations import Attempt, evaluate
        a = Attempt(id=1, phases={'fps': 30, 'entry': {'knee_min_deg': 150}, 'undetermined': {}})
        res = {r.key: r for r in evaluate(a, [])}
        self.assertEqual(res['entry.squat_depth'].state, 'not_evaluated')
        self.assertEqual(res['entry.squat_depth'].reason, 'no_reference')


# ------------------------------------------------------------------ страница результата
@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ResultPageTests(TestCase):
    def setUp(self):
        self.user = _verified_user()
        self.client.force_login(self.user)

    def _video(self, athlete='Anna', fps=30.0, **kw):
        return Video.objects.create(title='Попытка', declared_jump='', fps=fps, duration=3.5,
                                    owner=self.user, athlete=Athlete.by_name(athlete),
                                    original=SimpleUploadedFile('a.mp4', b'0'), **kw)

    def _with_report(self, fps=30.0, **jump):
        v = self._video(fps=fps)
        v.slowed.name = 'videos/slowed/x.mp4'
        v.status = Video.Status.DONE
        v.save()
        res = RuleBasedAssessor().assess(synthetic_jump(fps=fps, **jump), JumpContext('', 'auto'))
        pipeline.save_report(v, res, {'pose': 'synthetic', 'assessor': 'rule'})
        return v

    def test_old_attempt_with_only_video_opens(self):
        v = self._video(status=Video.Status.FAILED)
        for tab in ('analysis', 'history', 'notes'):
            page = self.client.get(reverse('analyzer:detail', args=[v.pk]) + f'?tab={tab}')
            self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Not evaluated')
        cmp_page = self.client.get(reverse('analyzer:compare', args=[v.pk]) + f'?with={self._video().pk}')
        self.assertEqual(cmp_page.status_code, 200)
        self.assertContains(cmp_page, 'No data')          # нет разбора — «Нет данных»

    def test_show_moment_buttons_have_saved_times(self):
        v = self._with_report()
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]))
        self.assertContains(page, 'Show moment')
        takeoff = v.report.takeoff_time
        self.assertContains(page, f'data-t="{takeoff}"')

    def test_manual_takeoff_persists(self):
        v = self._video()
        self.client.post(reverse('analyzer:takeoff', args=[v.pk]), {'time_s': '1,25'})
        v.refresh_from_db()
        self.assertEqual(v.takeoff_s, 1.25)
        page = self.client.get(reverse('analyzer:compare', args=[v.pk]) + f'?with={self._video().pk}')
        self.assertEqual(page.context['players']['a']['takeoff'], 1.25)
        self.assertTrue(page.context['players']['a']['takeoff_manual'])

    def test_sync_metadata_for_different_fps(self):
        a, b = self._with_report(fps=30.0), self._with_report(fps=25.0)
        page = self.client.get(reverse('analyzer:compare', args=[a.pk]) + f'?with={b.pk}')
        pa, pb = page.context['players']['a'], page.context['players']['b']
        for p in (pa, pb):
            # время файла при rel = +0.10 с → обратно в «секунды после отрыва» = 0.10
            rel = 0.10
            t_file = (p['takeoff'] + rel) * p['factor']
            self.assertAlmostEqual(t_file / p['factor'] - p['takeoff'], rel, places=6)
        self.assertNotEqual(pa['fps'], pb['fps'])
        for label in ('Air time', 'Time from take-off to the rotation position', 'Exit result'):
            self.assertContains(page, label)

    def test_poorly_visible_mark_roundtrip(self):
        v = self._with_report()
        url = reverse('analyzer:observation', args=[v.pk, 'takeoff.edge'])
        self.client.post(url, {'state': 'poor', 'reason': 'Лезвие закрыто другой ногой'})
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]))
        self.assertContains(page, 'Лезвие закрыто другой ногой')
        self.assertEqual(Observation.objects.get(video=v).state, 'poor')
        self.client.post(url, {'action': 'clear'})
        self.assertFalse(Observation.objects.filter(video=v).exists())

    def test_note_create_open_edit_delete(self):
        v = self._video()
        self.client.post(reverse('analyzer:note_create', args=[v.pk]),
                         {'text': 'правая рука раскрывается раньше', 'time_s': '3.2', 'author_name': 'Ирина'})
        note = CoachNote.objects.get(video=v)
        self.assertEqual((note.time_s, note.author_display), (3.2, self.user.username))
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]) + '?tab=notes')
        self.assertContains(page, '00:03.20')
        self.assertContains(page, 'data-t="3.2"')
        self.client.post(reverse('analyzer:note_update', args=[note.pk]), {'text': 'исправлено', 'time_s': ''})
        note.refresh_from_db()
        self.assertEqual((note.text, note.time_s), ('исправлено', None))
        self.client.post(reverse('analyzer:note_update', args=[note.pk]), {'action': 'delete'})
        self.assertFalse(CoachNote.objects.exists())

    def test_coach_label_by_group(self):
        from django.contrib.auth.models import Group, User
        coach = User.objects.create_user('coach1')
        coach.groups.add(Group.objects.get_or_create(name='coach')[0])
        v = self._video()
        CoachNote.objects.create(video=v, author=coach, text='x')
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]) + '?tab=notes')
        self.assertContains(page, 'Coach note')

    @override_settings(ANALYZER={**__import__('django.conf').conf.settings.ANALYZER, 'EDIT_REQUIRES_LOGIN': True})
    def test_editing_can_require_login(self):
        v = self._video()
        self.client.logout()
        r = self.client.post(reverse('analyzer:note_create', args=[v.pk]), {'text': 'x'})
        self.assertEqual(r.status_code, 404)

    def test_history_filters_default_to_current_jump(self):
        v = self._with_report(entry='toe_right')       # лутц
        self._with_report(entry='edge_left')           # сальхов — другой вид
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]) + '?tab=history')
        self.assertEqual(page.context['f_kind'], 'Lz')
        self.assertEqual(len(page.context['history_rows']), 1)


class MediaRangeTests(TestCase):
    def test_range_request_returns_partial_content(self):
        from django.conf import settings
        user = _verified_user()
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            from .media_serve import serve
            from django.test import RequestFactory
            video = Video.objects.create(owner=user, original=SimpleUploadedFile('v.mp4', bytes(range(256)) * 4))
            req = RequestFactory().get('/media/' + video.original.name, HTTP_RANGE='bytes=10-19')
            req.user = user
            resp = serve(req, video.original.name, document_root=directory)
            self.assertEqual(resp.status_code, 206)
            self.assertEqual(resp['Content-Range'], 'bytes 10-19/1024')
            self.assertEqual(b''.join(resp.streaming_content), bytes(range(10, 20)))
            resp.close()


class _FakeBlock:
    def __init__(self, text):
        self.type, self.text = 'text', text


class _FakeClient:
    """Подмена anthropic.Anthropic: запоминает запрос, отвечает заданным текстом или ошибкой."""

    def __init__(self, reply='Понимаю, после падений страшно.', error=None, stop='end_turn'):
        self.calls, self.reply, self.error, self.stop = [], reply, error, stop
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return mock.Mock(stop_reason=self.stop, content=[_FakeBlock(self.reply)])


@override_settings(ASSISTANT={**__import__('django.conf').conf.settings.ASSISTANT, 'SEND_FRAMES': True})
class AssistantTests(TestCase):
    _video = ResultPageTests._video
    _with_report = ResultPageTests._with_report

    def _send(self, text, **extra):
        import json
        return self.client.post(reverse('analyzer:assistant_send'), data=json.dumps({'text': text, 'allow_external_ai': True, **extra}),
                                content_type='application/json')

    def setUp(self):
        self.user = _verified_user()
        self.client.force_login(self.user)
        from . import views_assistant
        self.interval = mock.patch.object(views_assistant, 'MIN_INTERVAL_S', 0)
        self.interval.start()
        self.addCleanup(self.interval.stop)
        from . import assistant
        p = mock.patch.object(assistant, 'provider', return_value='anthropic')
        p.start()
        self.addCleanup(p.stop)
        # разбор прыжка в тестах — сразу, без фонового потока
        d = mock.patch.dict(assistant.DEFAULTS, {'ASYNC': False})
        d.start()
        self.addCleanup(d.stop)

    def _owned_report(self, username='skater'):
        from django.contrib.auth.models import User
        user = _verified_user(username)
        self.user = user
        v = self._with_report()
        v.owner = user
        v.save(update_fields=['owner'])
        self.client.force_login(user)
        return user, v

    _FRAMES = [{'phase': 'takeoff', 'time_s': 1.0, 'jpeg': b'\xff\xd8fake'},
               {'phase': 'landing', 'time_s': 1.6, 'jpeg': b'\xff\xd8fake2'}]

    def test_review_of_own_jump_sends_key_frames_and_structured_prompt(self):
        from . import assistant
        from .services import keyframes
        user, v = self._owned_report()
        fake = _FakeClient(reply='Вердикт: чисто.')
        with mock.patch.object(assistant, '_client', return_value=fake), \
                mock.patch.object(keyframes, 'extract', return_value=self._FRAMES) as ex:
            r = self._send('Оцени прыжок', attach_video=v.pk, include_frames=True)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data['status'], 'done')
        self.assertEqual(data['reply'], 'Вердикт: чисто.')
        self.assertTrue(data['with_frames'])
        ex.assert_called_once()
        content = fake.calls[0]['messages'][-1]['content']
        self.assertIsInstance(content, list)
        self.assertEqual([b['type'] for b in content].count('image'), 2)
        text = ''.join(b.get('text', '') for b in content if b['type'] == 'text')
        self.assertIn('<jump_analysis>', text)
        self.assertIn('Jump review', fake.calls[0]['system'] if isinstance(fake.calls[0]['system'], str)
                      else str(fake.calls[0]['system']))
        hist = self.client.get(reverse('analyzer:assistant_history')).json()
        self.assertEqual([m['role'] for m in hist['messages']], ['user', 'assistant'])
        self.assertTrue(hist['messages'][0]['with_frames'])
        self.assertIsNone(hist.get('pending'))
        # уведомление «Тони ответил» создано и сразу прочитано (ответ уже в чате)
        from profiles.models import Notification
        n = Notification.objects.get(user=user, kind=Notification.Kind.ASSISTANT_REPLY)
        self.assertIsNotNone(n.read_at)
        # следующий вопрос — без кадров, но история с пометкой
        with mock.patch.object(assistant, '_client', return_value=fake):
            self._send('А что тренировать?')
        self.assertNotIn("'image'", str(fake.calls[1]['messages']))

    def test_frames_never_for_someone_elses_video_or_restricted_minor(self):
        from datetime import date

        from django.contrib.auth.models import User

        from . import assistant
        from .services import keyframes
        user, v = self._owned_report('owner')
        other = _verified_user('coach')
        v.visibility = Video.Visibility.PUBLIC
        v.save(update_fields=['visibility'])
        self.client.force_login(other)
        fake = _FakeClient()
        with mock.patch.object(assistant, '_client', return_value=fake), \
                mock.patch.object(keyframes, 'extract', return_value=self._FRAMES) as ex:
            r = self._send('Оцени', attach_video=v.pk)
        self.assertEqual(r.status_code, 404)
        ex.assert_not_called()
        self.assertFalse(fake.calls)
        # подросток без согласия родителя — только цифры
        p = user.profile
        p.birth_date = date.today().replace(year=date.today().year - 13)
        p.save()
        self.assertFalse(assistant.can_send_frames(user, v))

    def test_running_job_is_polled_busy_and_resumed_in_history(self):
        from . import assistant
        from .models import AssistantJob
        user, v = self._owned_report()
        with mock.patch.dict(assistant.DEFAULTS, {'ASYNC': True}), \
                mock.patch.object(assistant.threading, 'Thread') as thread:
            r = self._send('Оцени', attach_video=v.pk)
        thread.return_value.start.assert_called_once()
        data = r.json()
        self.assertEqual(data['status'], 'running')
        job_url = reverse('analyzer:assistant_job', args=[data['job']])
        self.assertEqual(self.client.get(job_url).json()['status'], 'running')
        self.assertEqual(self.client.get(reverse('analyzer:assistant_history')).json()['pending']['job'], data['job'])
        self.assertEqual(self._send('Ну что?').status_code, 409)     # пока Тони смотрит — ждём
        # чужая сессия задачу не видит
        other = self.client_class()
        other.force_login(_verified_user('other'))
        self.assertEqual(other.get(job_url).status_code, 404)
        # поток закончил — опрос отдаёт ответ и переносит его в переписку
        with mock.patch.object(assistant, '_client', return_value=_FakeClient(reply='Готово.')), \
                mock.patch('analyzer.services.keyframes.extract', return_value=[]):
            assistant.run_job(data['job'])
        done = self.client.get(job_url).json()
        self.assertEqual((done['status'], done['reply']), ('done', 'Готово.'))
        self.assertEqual(AssistantJob.objects.get(pk=data['job']).status, AssistantJob.Status.DELIVERED)
        msgs = self.client.get(reverse('analyzer:assistant_history')).json()['messages']
        self.assertEqual([m['text'] for m in msgs], ['Оцени', 'Готово.'])

    def test_failed_review_returns_text_for_retry_and_reset_drops_jobs(self):
        import anthropic

        from . import assistant
        from .models import AssistantJob
        user, v = self._owned_report()
        err = anthropic.APIConnectionError(request=mock.Mock())
        with mock.patch.object(assistant, '_client', return_value=_FakeClient(error=err)), \
                mock.patch('analyzer.services.keyframes.extract', return_value=[]):
            r = self._send('Оцени', attach_video=v.pk)
        self.assertEqual(r.status_code, 503)
        self.assertEqual((r.json()['status'], r.json()['text']), ('failed', 'Оцени'))
        self.assertEqual(self.client.get(reverse('analyzer:assistant_history')).json()['messages'], [])
        self.client.post(reverse('analyzer:assistant_reset'))
        self.assertFalse(AssistantJob.objects.exists())

    def test_jump_without_analysis_is_refused(self):
        _, v = self._owned_report()
        v.report.delete()
        r = self._send('Оцени', attach_video=v.pk)
        self.assertEqual((r.status_code, r.json()['error']), (400, 'no_analysis'))

    def test_review_controls_on_video_page(self):
        _, v = self._owned_report()
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]))
        self.assertContains(page, f'data-assistant-review="{v.pk}"')
        self.assertContains(page, 'id="assistant-chips"')
        self.assertContains(page, f'<option value="{v.pk}" data-frames="1">')

    def test_button_and_greeting_on_every_page(self):
        self.client.cookies['django_language'] = 'ru'
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, 'id="assistant-open"')
        self.assertContains(page, 'Помощник')
        self.assertContains(page, 'Привет! Что хочешь сегодня спросить?')
        self.assertContains(page, 'Напиши вопрос или расскажи, что тебя тревожит…')
        self.assertContains(page, 'Отправить')
        self.assertContains(page, 'Помощник печатает…')
        self.assertNotContains(page, 'id="assistant-attach"')   # без видео — нечего прикладывать

    def test_chat_works_without_video_and_keeps_history_in_session(self):
        from . import assistant
        fake = _FakeClient()
        with mock.patch.object(assistant, '_client', return_value=fake):
            r = self._send('Я уже пять раз упала на акселе и теперь боюсь снова пробовать')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['reply'], 'Понимаю, после падений страшно.')
        call = fake.calls[0]
        self.assertEqual(call['model'], 'claude-opus-5-5')
        self.assertNotIn('<jump_analysis>', call['messages'][-1]['content'])
        hist = self.client.get(reverse('analyzer:assistant_history')).json()['messages']
        self.assertEqual([m['role'] for m in hist], ['user', 'assistant'])
        # повторное открытие окна / новая страница — переписка на месте, и уходит в модель целиком
        with mock.patch.object(assistant, '_client', return_value=fake):
            self._send('А что посмотреть на видео?')
        self.assertEqual(len(fake.calls[1]['messages']), 3)
        self.client.post(reverse('analyzer:assistant_reset'))
        self.assertEqual(self.client.get(reverse('analyzer:assistant_history')).json()['messages'], [])

    def test_analysis_is_sent_only_when_user_attaches_it_and_never_the_video(self):
        from . import assistant
        v = self._with_report()
        page = self.client.get(reverse('analyzer:detail', args=[v.pk]))
        self.assertContains(page, 'id="assistant-attach"')
        fake = _FakeClient()
        with mock.patch.object(assistant, '_client', return_value=fake):
            self._send('Почему так оценили?')
            self._send('А ещё?', attach_video=v.pk)
        first, second = fake.calls[0]['messages'][-1]['content'], fake.calls[1]['messages'][-1]['content']
        self.assertNotIn('<jump_analysis>', first)
        self.assertIn('<jump_analysis>', second)
        self.assertIn('measurements', second)
        for kw in fake.calls:
            blob = str(kw)
            self.assertNotIn('.mp4', blob)           # ни путей к видео, ни файлов
            self.assertNotIn("'image'", blob)
        hist = self.client.get(reverse('analyzer:assistant_history')).json()['messages']
        self.assertTrue(hist[2]['with_analysis'])
        self.assertNotIn('analysis', hist[2])        # сами данные браузеру не отдаём

    def test_failed_reply_keeps_text_out_of_history_for_retry(self):
        import anthropic
        from . import assistant
        err = anthropic.APIConnectionError(request=mock.Mock())
        with mock.patch.object(assistant, '_client', return_value=_FakeClient(error=err)):
            r = self._send('Помоги')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error'], 'unavailable')
        self.assertEqual(self.client.get(reverse('analyzer:assistant_history')).json()['messages'], [])
        with mock.patch.object(assistant, '_client', return_value=_FakeClient()):
            self.assertEqual(self._send('Помоги').status_code, 200)

    def test_refusal_and_limits(self):
        from . import assistant
        with mock.patch.object(assistant, '_client', return_value=_FakeClient(stop='refusal')):
            self.assertEqual(self._send('...').json()['error'], 'refused')
        self.assertEqual(self._send('').status_code, 400)
        self.assertEqual(self._send('x' * 2001).json()['error'], 'too_long')

    def test_api_key_comes_only_from_environment(self):
        from django.conf import settings as s
        self.assertNotIn('API_KEY', str(s.ASSISTANT))
        src = (Path(__file__).parent / 'assistant.py').read_text(encoding='utf-8')
        self.assertNotIn('sk-ant', src)
        self.assertNotIn('sk-or-', src)
        self.assertNotIn('sk-or-', str(s.ASSISTANT))


class OpenRouterAssistantTests(TestCase):
    """Тони через OpenRouter: ключ из окружения, reasoning_details возвращается модели без изменений."""

    def setUp(self):
        self.user = _verified_user()
        self.client.force_login(self.user)
        from . import views_assistant
        for target, kw in ((views_assistant, {'MIN_INTERVAL_S': 0}),):
            for k, v in kw.items():
                pt = mock.patch.object(target, k, v)
                pt.start()
                self.addCleanup(pt.stop)
        env = mock.patch.dict('os.environ', {'OPENROUTER_API_KEY': 'test-key'}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os_env = __import__('os').environ
        self._anth = os_env.pop('ANTHROPIC_API_KEY', None)
        self.addCleanup(lambda: self._anth and os_env.__setitem__('ANTHROPIC_API_KEY', self._anth))
        self.calls = []

    def _send(self, text):
        import json
        return self.client.post(reverse('analyzer:assistant_send'), data=json.dumps({'text': text, 'allow_external_ai': True}),
                                content_type='application/json')

    def _fake(self, url, payload, headers, timeout):
        self.calls.append((url, payload, headers))
        n = len(self.calls)
        return {'choices': [{'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': f'Ответ {n}',
            'reasoning_details': [{'type': 'reasoning.text', 'text': f'мысль {n}', 'signature': None}]}}]}

    def test_auto_provider_uses_openrouter_and_preserves_reasoning(self):
        from . import assistant
        self.assertEqual(assistant.provider(), 'openrouter')
        with mock.patch.object(assistant, '_post_json', side_effect=self._fake):
            self.assertEqual(self._send('Привет').json()['reply'], 'Ответ 1')
            self.assertEqual(self._send('Ты уверен?').json()['reply'], 'Ответ 2')
        url, first, headers = self.calls[0]
        self.assertIn('openrouter.ai', url)
        self.assertEqual(headers['Authorization'], 'Bearer test-key')
        self.assertEqual(first['model'], 'google/gemma-4-31b-it:free')
        self.assertEqual(first['reasoning'], {'enabled': True})
        self.assertEqual(first['messages'][0]['role'], 'system')
        msgs = self.calls[1][1]['messages']
        self.assertEqual([m['role'] for m in msgs], ['system', 'user', 'assistant', 'user'])
        self.assertEqual(msgs[2]['reasoning_details'],
                         [{'type': 'reasoning.text', 'text': 'мысль 1', 'signature': None}])
        hist = self.client.get(reverse('analyzer:assistant_history')).json()['messages']
        self.assertNotIn('reasoning_details', str(hist))   # браузеру — только тексты

    def test_errors_keep_text_for_retry(self):
        import urllib.error
        from . import assistant
        bad_key = urllib.error.HTTPError('u', 401, 'no', {}, None)
        with mock.patch.object(assistant, '_post_json', side_effect=bad_key):
            self.assertEqual(self._send('Помоги').json()['error'], 'not_configured')
        with mock.patch.object(assistant, '_post_json', side_effect=urllib.error.URLError('down')):
            self.assertEqual(self._send('Помоги').status_code, 503)
        with mock.patch.object(assistant, '_post_json', return_value={'error': {'code': 429}}):
            self.assertEqual(self._send('Помоги').json()['error'], 'unavailable')
        self.assertEqual(self.client.get(reverse('analyzer:assistant_history')).json()['messages'], [])

    def test_no_key_means_not_configured(self):
        from . import assistant
        with mock.patch.dict('os.environ', {'OPENROUTER_API_KEY': ''}),                 self.settings(ASSISTANT={'PROVIDER': 'openrouter'}):
            self.assertEqual(self._send('Привет').json()['error'], 'not_configured')


class TouchdownRuleTests(TestCase):
    """Недокрут — по положению в момент касания льда; доворот на льду не засчитывается."""

    def test_under_rotation_measured_at_first_ice_contact(self):
        ctx = JumpContext('3T', 'ccw')
        rb = RuleBasedAssessor(LEARNED_RECOGNITION=False)
        plain = rb.assess(synthetic_jump(revs=2.62), ctx)
        turned = rb.assess(synthetic_jump(revs=2.62, ice_turn=160), ctx)
        self.assertAlmostEqual(plain.landing_time, 1.5 + 0.6, delta=0.03)
        self.assertAlmostEqual(turned.landing_time, plain.landing_time, delta=0.01)
        self.assertEqual(plain.rotation_mark, '<')
        self.assertEqual(turned.rotation_mark, '<')        # доворот на льду недокрут не «лечит»
        self.assertAlmostEqual(turned.metrics['deficit_deg'], plain.metrics['deficit_deg'], delta=10)
        self.assertGreater(turned.metrics['phases']['landing']['rotation_after_contact_deg'], 100)


# Обученная модель (ml_models/jump_classifier.onnx) не должна влиять на тесты правил:
# по умолчанию она выключена; её путь проверяет LearnedRecognitionTests с подменённым ответом.
_learned_off = None


def setUpModule():
    global _learned_off
    from .services.assessment import learned
    _learned_off = mock.patch.object(learned, 'available', return_value=False)
    _learned_off.start()


def tearDownModule():
    _learned_off.stop()


class LearnedRecognitionTests(TestCase):
    def _assess(self, pred, **kw):
        from .services.assessment import learned
        with mock.patch.object(learned, 'available', return_value=True), \
                mock.patch.object(learned, 'predict', return_value=pred), \
                mock.patch.object(learned, 'model_info', return_value={'name': 'test'}):
            return RuleBasedAssessor().assess(synthetic_jump(**kw), JumpContext('', 'auto'))

    def _pred(self, kind, p, revs, rp):
        from .services.assessment.learned import Prediction
        return Prediction(kind=kind, kind_p=p, revs=revs, revs_p=rp, kind_probs={kind: p})

    def test_confident_network_overrides_rules_and_is_explained(self):
        res = self._assess(self._pred('Lz', 0.9, 3, 0.8), entry='toe_left')   # правила: тулуп
        self.assertEqual(res.target_jump, '3Lz')
        codes = [n.code for n in res.recognition]
        self.assertIn('rec_learned', codes)
        self.assertIn('rec_rules_disagree', codes)          # «проверьте вручную»
        self.assertEqual(res.metrics['learned']['kind'], 'Lz')

    def test_unsure_network_falls_back_to_rules(self):
        res = self._assess(self._pred('Lz', 0.4, 3, 0.4), entry='toe_left')
        self.assertEqual(res.recognized_kind, 'T')
        self.assertNotIn('rec_learned', [n.code for n in res.recognition])

    def test_sequence_shape_matches_model_input(self):
        from .services.assessment import learned
        from .services.assessment.cleanup import fix_left_right
        from .services.assessment.features import compute
        pose, _ = fix_left_right(synthetic_jump())
        x = learned.sequence(pose, compute(pose), 100)
        self.assertEqual(x.shape, (learned.T_LEN, learned.N_CH))   # N_CH включает канал видимости
        self.assertFalse(np.isnan(x).any())


def _google_enabled_settings():
    """Настройки с ненастоящими ключами Google — для тестов кнопки и потока OAuth."""
    from django.conf import settings
    google = {**settings.SOCIALACCOUNT_PROVIDERS['google'],
              'APPS': [{'client_id': 'test-client-id', 'secret': 'test-secret', 'key': ''}]}
    return override_settings(GOOGLE_OAUTH_ENABLED=True,
                             SOCIALACCOUNT_PROVIDERS={'google': google})


class LoginTests(TestCase):
    """Вход по логину/паролю (allauth), выход POST-запросом, меню, безопасный next."""
    def setUp(self):
        from django.contrib.auth.models import User
        self.user = User.objects.create_user('skater', 'skater@example.com', 'Ice-pass-123')
        # анкета профиля уже пройдена — проверяем сам вход, а не первый визит
        self.user.profile.onboarding = 'done'
        self.user.profile.save(update_fields=['onboarding'])
        self.login_url = reverse('account_login')

    def test_login_page_without_google(self):
        page = self.client.get(self.login_url)
        self.assertEqual(page.status_code, 200)
        self.assertTemplateUsed(page, 'analyzer/base.html')
        self.assertContains(page, 'name="login"')
        self.assertContains(page, 'name="password"')
        self.assertNotContains(page, 'Continue with Google')

    def test_login_page_translated(self):
        self.client.cookies['django_language'] = 'ru'
        self.assertContains(self.client.get(self.login_url), 'Войти')

    def test_password_login_redirects_to_videos(self):
        r = self.client.post(self.login_url, {'login': 'skater', 'password': 'Ice-pass-123'})
        self.assertRedirects(r, reverse('social:feed'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)

    def test_login_returns_to_safe_next(self):
        target = reverse('analyzer:errors')
        page = self.client.get(self.login_url, {'next': target})
        self.assertContains(page, f'value="{target}"')
        r = self.client.post(self.login_url, {'login': 'skater', 'password': 'Ice-pass-123',
                                              'next': target})
        self.assertRedirects(r, target, fetch_redirect_response=False)

    def test_login_ignores_external_next(self):
        r = self.client.post(self.login_url, {'login': 'skater', 'password': 'Ice-pass-123',
                                              'next': 'https://evil.example.com/'})
        self.assertRedirects(r, reverse('social:feed'), fetch_redirect_response=False)

    def test_wrong_password(self):
        r = self.client.post(self.login_url, {'login': 'skater', 'password': 'wrong'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'not correct')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_existing_superuser_logs_in_everywhere(self):
        from django.contrib.auth.models import User
        User.objects.create_superuser('admin', 'admin@example.com', 'Admin-pass-123')
        r = self.client.post(self.login_url, {'login': 'admin', 'password': 'Admin-pass-123'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 200)
        self.client.logout()
        self.assertTrue(self.client.login(username='admin', password='Admin-pass-123'))

    def test_guest_sees_landing_user_sees_videos(self):
        page = self.client.get(reverse('analyzer:list'))
        self.assertTemplateUsed(page, 'analyzer/landing.html')
        self.assertContains(page, 'Start using Skivo')
        self.assertContains(page, f'href="{reverse("account_signup")}"')
        self.assertNotContains(page, 'name="original"')          # формы загрузки у гостя на главной нет
        self.client.login(username='skater', password='Ice-pass-123')
        page = self.client.get(reverse('analyzer:list'))
        self.assertTemplateNotUsed(page, 'analyzer/landing.html')
        self.assertContains(page, 'name="original"')

    def test_menu_guest_and_user(self):
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, self.login_url + '?next=')
        self.assertNotContains(page, 'Log out')
        self.client.login(username='skater', password='Ice-pass-123')
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, 'skater')
        self.assertContains(page, f'action="{reverse("account_logout")}" method="post"')
        self.assertNotContains(page, self.login_url + '?next=')

    def test_logout_post_only_and_redirects_home(self):
        self.client.login(username='skater', password='Ice-pass-123')
        self.client.get(reverse('account_logout'))          # GET не выходит
        self.assertIn('_auth_user_id', self.client.session)
        r = self.client.post(reverse('account_logout'))
        self.assertRedirects(r, reverse('analyzer:list'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_logout_requires_csrf(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.login(username='skater', password='Ice-pass-123')
        self.assertEqual(client.post(reverse('account_logout')).status_code, 403)
        self.assertIn('_auth_user_id', client.session)

    # как в макете: только email и пароль; имя пользователя создаётся само и меняется в анкете
    SIGNUP = {'email': 'newbie@example.com', 'password1': 'Ice-pass-123'}

    def test_signup_creates_account_logs_in_and_starts_onboarding(self):
        from django.contrib.auth.models import User
        from django.core import mail
        page = self.client.get(reverse('account_signup'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="password2"')
        self.assertNotContains(page, 'name="username"')
        r = self.client.post(reverse('account_signup'), self.SIGNUP)
        user = User.objects.get(email='newbie@example.com')
        self.assertTrue(user.username)                 # создано автоматически
        self.assertTrue(user.check_password('Ice-pass-123'))
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        # сразу анкета: почта просто привязана, без письма и экрана «Проверьте почту»
        self.assertTrue(r['Location'].startswith(reverse('profiles:onboarding')))
        self.assertEqual(user.email, 'newbie@example.com')
        self.assertEqual(user.profile.onboarding, 'pending')
        self.assertEqual(len(mail.outbox), 0)

    def test_signup_validates_email_and_password(self):
        from django.contrib.auth.models import User
        bad = [dict(self.SIGNUP, email=''),
               dict(self.SIGNUP, email='not-an-email'),
               dict(self.SIGNUP, email='SKATER@example.com'),      # email уже занят
               dict(self.SIGNUP, password1='12345678'),            # только цифры
               dict(self.SIGNUP, password1='short')]
        for data in bad:
            r = self.client.post(reverse('account_signup'), data)
            self.assertEqual(r.status_code, 200, data)
        self.assertFalse(User.objects.filter(email='newbie@example.com').exists())
        self.assertEqual(User.objects.count(), 1)

    def test_signup_requires_csrf(self):
        from django.test import Client
        r = Client(enforce_csrf_checks=True).post(reverse('account_signup'), self.SIGNUP)
        self.assertEqual(r.status_code, 403)

    @override_settings(ACCOUNT_PASSWORD_SIGNUP_OPEN=False)
    def test_signup_can_be_closed(self):
        from django.contrib.auth.models import User
        self.client.post(reverse('account_signup'), self.SIGNUP)
        self.assertFalse(User.objects.filter(email='newbie@example.com').exists())
        self.assertNotContains(self.client.get(self.login_url), reverse('account_signup'))

    def test_login_page_links_to_signup_and_reset(self):
        page = self.client.get(self.login_url)
        self.assertContains(page, reverse('account_signup'))
        self.assertContains(page, reverse('account_reset_password'))
        self.assertEqual(self.client.get(reverse('account_reset_password')).status_code, 200)

    def test_login_by_email(self):
        r = self.client.post(self.login_url, {'login': 'skater@example.com', 'password': 'Ice-pass-123'})
        self.assertRedirects(r, reverse('social:feed'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)

    def test_google_routes_without_keys(self):
        # провайдер не настроен: страница входа работает, вход через Google недоступен
        self.assertEqual(self.client.get(self.login_url).status_code, 200)
        self.assertEqual(self.client.post(reverse('google_login')).status_code, 404)
        self.assertEqual(self.client.get(reverse('google_callback')).status_code, 404)


class GoogleLoginTests(TestCase):
    """Google OAuth с ненастоящими ключами: кнопка, POST+CSRF, PKCE, области, аккаунт по uid."""
    CLAIMS = {'sub': '1234567890', 'email': 'skater@gmail.com', 'email_verified': True,
              'name': 'Ice Skater', 'given_name': 'Ice', 'family_name': 'Skater',
              'iss': 'https://accounts.google.com', 'aud': 'test-client-id'}

    def setUp(self):
        self.override = _google_enabled_settings()
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_button_is_csrf_post_form(self):
        page = self.client.get(reverse('account_login'), {'next': '/errors/'})
        self.assertContains(page, 'Continue with Google')
        html = page.content.decode()
        end = html.index('class="sk-google"')
        form = html[html.rindex('<form', 0, end):end]
        self.assertIn('method="post"', form)
        self.assertIn(reverse('google_login'), form)
        self.assertIn('csrfmiddlewaretoken', form)
        self.assertIn('value="/errors/"', form)

    def test_get_does_not_start_oauth(self):
        r = self.client.get(reverse('google_login'))
        self.assertEqual(r.status_code, 200)        # страница подтверждения, без редиректа

    def test_post_redirects_with_pkce_and_scopes(self):
        from urllib.parse import parse_qs, urlparse
        r = self.client.post(reverse('google_login'))
        self.assertEqual(r.status_code, 302)
        url = urlparse(r['Location'])
        self.assertEqual(url.netloc, 'accounts.google.com')
        q = parse_qs(url.query)
        self.assertEqual(set(q['scope'][0].split()), {'openid', 'email', 'profile'})
        self.assertEqual(q['code_challenge_method'], ['S256'])
        self.assertTrue(q['code_challenge'][0])
        self.assertEqual(q['client_id'], ['test-client-id'])
        self.assertTrue(q['redirect_uri'][0].endswith('/accounts/google/login/callback/'))
        return q['state'][0]

    def _google_login(self, claims):
        """POST → state; callback с подменённым обменом кода и id_token (сети нет)."""
        from allauth.socialaccount.providers.google.views import GoogleOAuth2Adapter
        from allauth.socialaccount.providers.oauth2.views import OAuth2Adapter
        self.client.logout()
        state = self.test_post_redirects_with_pkce_and_scopes()
        token = {'access_token': 'at', 'id_token': 'idt', 'expires_in': 3600}
        with mock.patch.object(OAuth2Adapter, 'get_access_token_data', return_value=token), \
                mock.patch.object(GoogleOAuth2Adapter, '_decode_id_token', return_value=claims):
            return self.client.get(reverse('google_callback'), {'state': state, 'code': 'c'})

    def test_first_login_creates_account_and_repeat_reuses_it(self):
        from allauth.socialaccount.models import SocialAccount
        r = self._google_login(self.CLAIMS)
        # первый вход нового пользователя — сначала анкета профиля, потом список видео
        self.assertRedirects(r, reverse('profiles:onboarding') + '?next=%2Ffeed%2F',
                             fetch_redirect_response=False)
        account = SocialAccount.objects.get(provider='google', uid='1234567890')
        self.assertEqual(int(self.client.session['_auth_user_id']), account.user_id)
        self.assertEqual(account.user.email, 'skater@gmail.com')
        self._google_login(self.CLAIMS)
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(int(self.client.session['_auth_user_id']), account.user_id)

    def test_no_auto_link_by_matching_email(self):
        from allauth.socialaccount.models import SocialAccount
        from django.contrib.auth.models import User
        User.objects.create_user('owner', 'skater@gmail.com', 'Ice-pass-123')
        self._google_login(self.CLAIMS)
        self.assertFalse(SocialAccount.objects.filter(user__username='owner').exists())
        self.assertNotEqual(self.client.session.get('_auth_user_id'),
                            str(User.objects.get(username='owner').pk))
