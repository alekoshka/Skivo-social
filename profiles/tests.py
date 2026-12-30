"""Тесты модуля профиля: роли, знакомство, настройки, аватар, тренеры, приватность видео,
статистика, ИИ-контекст, уведомления, удаление аккаунта, безопасность."""
import io
import json
import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from analyzer.models import CoachNote, JumpError, JumpReport, Video

from . import ai_context, notify, stats
from .models import CoachLink, Conversation, Follow, HiddenViewer, Message, Notification, Profile, TrainingGoal

MEDIA = tempfile.mkdtemp(prefix='fja-profiles-')
PASSWORD = 'Ice-pass-123'


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def make_user(username, role='athlete', done=True, **profile):
    user = User.objects.create_user(username, f'{username}@example.com', PASSWORD)
    p = user.profile
    p.role = role
    p.birth_date = date(1995, 1, 1)
    cache.clear()
    if done:
        p.onboarding = Profile.Onboarding.DONE
    for k, v in profile.items():
        setattr(p, k, v)
    p.save()
    Profile.objects.filter(pk=p.pk).update(age_verified_at=timezone.now())
    p.refresh_from_db()
    return user


def make_video(owner=None, visibility='private', title='Jump', **kw):
    return Video.objects.create(title=title, owner=owner, visibility=visibility,
                                original=SimpleUploadedFile('a.mp4', b'0'), **kw)


def make_report(video, code='2A', verdict='clean', total='3.30', errors=(), air=0.55):
    r = JumpReport.objects.create(video=video, recognized_jump=code, verdict=verdict,
                                  base_value_declared=Decimal('3.30'), base_value=Decimal('3.30'),
                                  total=Decimal(total), metrics={'air_time_s': air})
    for code_ in errors:
        JumpError.objects.create(report=r, code=code_, severity='major', start_time=1, end_time=1.2,
                                 confidence=0.9)
    return r


def png_bytes(size=(64, 48), fmt='PNG', exif=None):
    from PIL import Image
    buf = io.BytesIO()
    img = Image.new('RGB', size, (200, 30, 30))
    kwargs = {'exif': exif} if exif is not None else {}
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


@override_settings(MEDIA_ROOT=MEDIA)
class ProfileModelTests(TestCase):
    def test_profile_created_with_user_and_coach_group(self):
        u = User.objects.create_user('newbie', password=PASSWORD)
        self.assertEqual(u.profile.onboarding, Profile.Onboarding.PENDING)
        u.profile.role = Profile.Role.COACH
        u.profile.save()
        self.assertTrue(u.groups.filter(name='coach').exists())
        u.profile.role = Profile.Role.ATHLETE
        u.profile.save()
        self.assertFalse(u.groups.filter(name='coach').exists())

    def test_minor_rules(self):
        u = make_user('kid', birth_date=date.today().replace(year=date.today().year - 12),
                      profile_visibility='public', default_video_visibility='public')
        p = u.profile
        self.assertTrue(p.is_minor and p.restricted)
        self.assertEqual(p.effective_profile_visibility, 'private')
        self.assertEqual(p.effective_video_visibility, 'private')
        p.guardian_consent_at = timezone.now()
        self.assertTrue(p.restricted)
        p.guardian_verified_at = timezone.now()
        self.assertFalse(p.restricted)
        self.assertEqual(p.effective_profile_visibility, 'private')   # всё равно приватный

    def test_admin_role_label(self):
        admin = User.objects.create_superuser('boss', 'b@example.com', PASSWORD)
        self.assertEqual(admin.profile.role_label, 'Admin')

    def test_existing_users_migration_marks_dismissed(self):
        from importlib import import_module

        from django.apps import apps
        mig = import_module('profiles.migrations.0002_existing_users')
        u = User.objects.create_user('legacy', password=PASSWORD)
        Profile.objects.filter(user=u).delete()
        mig.create_profiles(apps, None)
        self.assertEqual(Profile.objects.get(user=u).onboarding, 'dismissed')


@override_settings(MEDIA_ROOT=MEDIA)
class OnboardingTests(TestCase):
    def test_first_login_goes_to_onboarding_and_keeps_next(self):
        User.objects.create_user('fresh', password=PASSWORD)
        r = self.client.post(reverse('account_login'), {'login': 'fresh', 'password': PASSWORD,
                                                         'next': '/errors/'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r['Location'].startswith(reverse('profiles:onboarding')))
        self.assertIn('next=%2Ferrors%2F', r['Location'])

    def test_completed_profile_logs_in_normally(self):
        make_user('veteran')
        r = self.client.post(reverse('account_login'), {'login': 'veteran', 'password': PASSWORD})
        self.assertRedirects(r, reverse('social:feed'), fetch_redirect_response=False)

    def test_walk_through_steps(self):
        u = User.objects.create_user('walker', password=PASSWORD)
        self.client.force_login(u)
        step = lambda s: reverse('profiles:onboarding_step', args=[s])
        r = self.client.post(step('role'), {'r-role': 'athlete', 'next': '/'})
        self.assertTrue(r['Location'].startswith(step('profile')))
        page = self.client.get(r['Location'])
        self.assertContains(page, reverse('profiles:username_check'))
        # дата рождения несовершеннолетнего → появляется шаг согласия родителя
        kid = (date.today() - timedelta(days=365 * 13)).isoformat()
        r = self.client.post(step('profile'), {'u-full_name': 'Ann  Ice', 'u-username': 'ann_ice',
                                               'a-birth_date': kid, 'a-country': 'Kazakhstan', 'next': '/'})
        self.assertTrue(r['Location'].startswith(step('guardian')))
        page = self.client.get(step('guardian'))
        self.assertContains(page, 'Parent or guardian consent')
        self.assertNotContains(page, 'value="skip"')          # этот шаг не пропускается
        r = self.client.post(step('guardian'), {'g-guardian_name': 'Mom', 'g-guardian_email': 'mom@example.com',
                                                'g-confirm': 'on', 'next': '/'})
        self.assertRedirects(r, '/', fetch_redirect_response=False)
        p = Profile.objects.get(user=u)
        self.assertEqual(p.onboarding, 'done')
        self.assertEqual(p.country, 'Kazakhstan')
        self.assertIsNotNone(p.guardian_consent_at)
        self.assertFalse(p.has_guardian_consent)
        u.refresh_from_db()
        self.assertEqual((u.username, u.first_name, u.last_name), ('ann_ice', 'Ann', 'Ice'))
        # анкета пройдена — ссылка без шага ведёт в профиль
        self.assertRedirects(self.client.get(reverse('profiles:onboarding')), reverse('profiles:home'),
                             fetch_redirect_response=False)

    def test_adult_skips_guardian_and_skip_saves_nothing(self):
        u = User.objects.create_user('adult', password=PASSWORD)
        self.client.force_login(u)
        step = lambda s: reverse('profiles:onboarding_step', args=[s])
        r = self.client.post(step('role'), {'action': 'skip', 'r-role': 'coach', 'next': '/'})
        self.assertTrue(r['Location'].startswith(step('profile')))
        self.assertEqual(Profile.objects.get(user=u).role, 'athlete')
        r = self.client.post(step('profile'), {'action': 'skip', 'next': '/'})
        self.assertRedirects(r, '/', fetch_redirect_response=False)
        self.assertEqual(Profile.objects.get(user=u).onboarding, 'done')
        # неизвестный или ненужный шаг → первый шаг
        self.assertRedirects(self.client.get(step('guardian')), step('role'), fetch_redirect_response=False)

    def test_finish_later_and_validation(self):
        make_user('taken')
        u = User.objects.create_user('lazy', password=PASSWORD)
        self.client.force_login(u)
        r = self.client.post(reverse('profiles:onboarding_step', args=['profile']),
                             {'u-username': 'TAKEN', 'next': '/'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'This username is already taken.')
        r = self.client.post(reverse('profiles:onboarding_step', args=['profile']), {'action': 'later', 'next': '/'})
        self.assertEqual(Profile.objects.get(user=u).onboarding, 'dismissed')

    def test_username_check(self):
        make_user('taken')
        u = User.objects.create_user('me', password=PASSWORD)
        url = reverse('profiles:username_check')
        self.assertEqual(self.client.get(url, {'u': 'x'}).status_code, 302)   # только вошедшим
        self.client.force_login(u)
        self.assertFalse(self.client.get(url, {'u': 'Taken'}).json()['ok'])
        self.assertFalse(self.client.get(url, {'u': 'bad name!'}).json()['ok'])
        self.assertTrue(self.client.get(url, {'u': 'me'}).json()['ok'])       # своё имя — свободно
        self.assertTrue(self.client.get(url, {'u': 'new.skater'}).json()['ok'])

    def test_external_next_is_ignored(self):
        self.client.force_login(User.objects.create_user('x', password=PASSWORD))
        r = self.client.post(reverse('profiles:onboarding_step', args=['role']),
                             {'action': 'later', 'next': 'https://evil.example.com/'})
        self.assertRedirects(r, reverse('profiles:home'), fetch_redirect_response=False)


@override_settings(MEDIA_ROOT=MEDIA)
class SettingsTests(TestCase):
    def setUp(self):
        self.user = make_user('setter')
        self.client.force_login(self.user)

    def test_settings_page_and_edit_page_render(self):
        page = self.client.get(reverse('profiles:settings'))
        self.assertEqual(page.status_code, 200)
        for section in ('id="privacy"', 'id="notifications"', 'id="preferences"', 'id="account"',
                        reverse('account_logout'), reverse('profiles:export'), reverse('profiles:delete')):
            self.assertContains(page, section)
        # старая вкладка «Профиль» переехала на страницу редактирования
        self.assertRedirects(self.client.get(reverse('profiles:settings'), {'tab': 'profile'}),
                             reverse('profiles:edit'), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse('profiles:edit')).status_code, 200)

    def test_save_profile_and_unique_username(self):
        make_user('taken')
        data = {'u-username': 'TAKEN', 'u-full_name': 'Anna Maria Ice', 'r-role': 'athlete'}
        r = self.client.post(reverse('profiles:edit'), data)
        self.assertContains(r, 'already taken')
        data['u-username'] = 'setter2'
        data.update({'s-height_cm': '160', 'a-bio': 'Hi', 's-learning_jumps': ['2A']})
        r = self.client.post(reverse('profiles:edit'), data)
        self.assertRedirects(r, reverse('profiles:home'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'setter2')
        self.assertEqual((self.user.first_name, self.user.last_name), ('Anna', 'Maria Ice'))
        self.assertEqual(self.user.profile.height_cm, 160)
        self.assertEqual(self.user.profile.learning_jumps, ['2A'])

    def test_edit_with_photo(self):
        r = self.client.post(reverse('profiles:edit'), {
            'u-username': 'setter', 'r-role': 'athlete',
            'av-avatar': SimpleUploadedFile('me.png', png_bytes(), content_type='image/png')})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Profile.objects.get(user=self.user).avatar.name.endswith('.webp'))

    def test_autosave_answers_json(self):
        url = reverse('profiles:settings')
        hdr = {'HTTP_X_REQUESTED_WITH': 'fetch'}
        r = self.client.post(url, {'tab': 'notifications', 'n-notify_coach_inapp': 'on'}, **hdr)
        self.assertEqual(r.json(), {'ok': True, 'message': 'Saved.', 'reload': False})
        p = Profile.objects.get(user=self.user)
        self.assertTrue(p.notify_coach_inapp)
        self.assertFalse(p.notify_analysis_email)
        r = self.client.post(url, {'tab': 'privacy', 'p-profile_visibility': 'nobody',
                                   'p-default_video_visibility': 'private'}, **hdr)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()['ok'])
        r = self.client.post(url, {'tab': 'preferences', 'pref-language': 'de', 'pref-theme': 'light'}, **hdr)
        self.assertTrue(r.json()['reload'])
        self.assertEqual(r.cookies['django_language'].value, 'de')

    def test_language_cookie_and_theme(self):
        r = self.client.post(reverse('profiles:settings'),
                             {'tab': 'preferences', 'pref-language': 'ru', 'pref-theme': 'dark'})
        self.assertEqual(r.cookies['django_language'].value, 'ru')
        page = self.client.get(reverse('profiles:home'))
        self.assertContains(page, 'data-theme="dark"')
        self.assertContains(page, 'Мой профиль')

    def test_minor_cannot_be_public(self):
        p = self.user.profile
        p.birth_date = date.today().replace(year=date.today().year - 15)
        p.save()
        make_video(self.user, 'public')
        r = self.client.post(reverse('profiles:settings'), {'tab': 'privacy', 'p-profile_visibility': 'public',
                                                            'p-default_video_visibility': 'public'})
        self.assertEqual(r.status_code, 200)        # выбор «public» недоступен
        p.refresh_from_db()
        self.assertEqual(p.profile_visibility, 'private')
        r = self.client.post(reverse('profiles:settings'), {'tab': 'privacy', 'p-profile_visibility': 'private',
                                                            'p-default_video_visibility': 'private',
                                                            'p-messages_from': 'everyone'})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Video.objects.filter(owner=self.user, visibility='public').exists())

    def test_role_change_blocked_with_active_athletes(self):
        coach = make_user('cc', role='coach')
        CoachLink.objects.create(athlete=self.user, coach=coach, initiated_by=coach, status='accepted')
        self.client.force_login(coach)
        r = self.client.post(reverse('profiles:edit'), {'u-username': 'cc', 'r-role': 'athlete'})
        self.assertContains(r, 'End those links')


@override_settings(MEDIA_ROOT=MEDIA)
class AvatarTests(TestCase):
    def setUp(self):
        self.user = make_user('pic')
        self.client.force_login(self.user)

    def test_upload_reencodes_and_strips_metadata(self):
        from PIL import Image
        exif = Image.Exif()
        exif[0x010F] = 'SecretCam'           # Make
        raw = png_bytes((900, 600), 'JPEG', exif=exif.tobytes())
        r = self.client.post(reverse('profiles:avatar_upload'),
                             {'avatar': SimpleUploadedFile('me.jpg', raw, content_type='image/jpeg')})
        self.assertEqual(r.status_code, 302)
        p = Profile.objects.get(user=self.user)
        self.assertTrue(p.avatar.name.endswith('.webp'))
        with Image.open(p.avatar.path) as img:
            self.assertEqual(img.format, 'WEBP')
            self.assertEqual(img.size, (512, 512))
            self.assertNotIn(0x010F, img.getexif())
        old = p.avatar.path
        self.client.post(reverse('profiles:avatar_upload'),
                         {'avatar': SimpleUploadedFile('me.png', png_bytes(), content_type='image/png')})
        self.assertFalse(Path(old).exists())       # старый файл удалён
        self.client.post(reverse('profiles:avatar_remove'))
        self.assertFalse(Profile.objects.get(user=self.user).avatar)

    def test_tiff_disguised_as_png_is_rejected(self):
        raw = png_bytes(fmt='TIFF')
        response = self.client.post(reverse('profiles:avatar_upload'),
                                    {'avatar': SimpleUploadedFile('photo.png', raw, content_type='image/png')},
                                    follow=True)
        self.assertFalse(Profile.objects.get(user=self.user).avatar)
        self.assertContains(response, 'msg-error')

    def test_rejects_fake_and_large_files(self):
        r = self.client.post(reverse('profiles:avatar_upload'),
                             {'avatar': SimpleUploadedFile('x.png', b'<?php echo 1; ?>', content_type='image/png')},
                             follow=True)
        self.assertFalse(Profile.objects.get(user=self.user).avatar)
        self.assertContains(r, 'msg-error')
        gif = png_bytes(fmt='GIF')
        self.client.post(reverse('profiles:avatar_upload'),
                         {'avatar': SimpleUploadedFile('x.gif', gif, content_type='image/gif')})
        self.assertFalse(Profile.objects.get(user=self.user).avatar)
        with override_settings(PROFILES={'AVATAR_MAX_MB': 0}):
            self.client.post(reverse('profiles:avatar_upload'),
                             {'avatar': SimpleUploadedFile('x.png', png_bytes(), content_type='image/png')})
        self.assertFalse(Profile.objects.get(user=self.user).avatar)


@override_settings(MEDIA_ROOT=MEDIA)
class CoachLinkTests(TestCase):
    def setUp(self):
        self.athlete = make_user('skater')
        self.coach = make_user('coachy', role='coach')
        self.stranger = make_user('stranger')

    def _request(self, who, target):
        self.client.force_login(who)
        return self.client.post(reverse('profiles:coach_request'), {'username': target})

    def test_request_accept_and_notifications(self):
        self._request(self.athlete, 'COACHY')
        link = CoachLink.objects.get()
        self.assertEqual((link.athlete, link.coach, link.status), (self.athlete, self.coach, 'pending'))
        self.assertEqual(Notification.objects.get(user=self.coach).kind, 'coach_request')
        # отправитель не может принять свой же запрос
        self.assertEqual(self.client.post(reverse('profiles:coach_respond', args=[link.pk, 'accept'])).status_code, 404)
        self.client.force_login(self.coach)
        self.client.post(reverse('profiles:coach_respond', args=[link.pk, 'accept']))
        link.refresh_from_db()
        self.assertEqual(link.status, 'accepted')
        self.assertTrue(Notification.objects.filter(user=self.athlete, kind='coach_accepted').exists())
        self.assertEqual(self.client.get(reverse('profiles:coaching')).status_code, 200)

    def test_invalid_targets_and_duplicates(self):
        r = self._request(self.athlete, 'stranger')             # не тренер
        self.assertFalse(CoachLink.objects.exists())
        self._request(self.athlete, 'skater')                    # сам себе
        self._request(self.athlete, 'nobody')
        self.assertFalse(CoachLink.objects.exists())
        self._request(self.athlete, 'coachy')
        self._request(self.athlete, 'coachy')
        self.assertEqual(CoachLink.objects.count(), 1)
        self._request(self.coach, 'skater')                     # встречный запрос — тоже дубль
        self.assertEqual(CoachLink.objects.count(), 1)

    def test_strangers_cannot_touch_links(self):
        self._request(self.athlete, 'coachy')
        link = CoachLink.objects.get()
        self.client.force_login(self.stranger)
        for action in ('accept', 'decline', 'cancel', 'end'):
            self.assertEqual(self.client.post(reverse('profiles:coach_respond', args=[link.pk, action])).status_code, 404)
        self.assertEqual(self.client.post(reverse('profiles:coach_sharing', args=[link.pk])).status_code, 404)

    def test_coach_sees_only_shared_sections(self):
        link = CoachLink.objects.create(athlete=self.athlete, coach=self.coach, initiated_by=self.athlete,
                                        status='accepted', share_profile=True)
        private = make_video(self.athlete, 'private', title='Secret axel')
        make_report(private)
        self.athlete.profile.height_cm = 158
        self.athlete.profile.save()
        self.client.force_login(self.coach)
        page = self.client.get(reverse('profiles:view', args=['skater']))
        self.assertContains(page, 'Statistics are not shared with you')
        self.assertNotContains(page, '158')
        self.assertNotContains(page, 'Secret axel')
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[private.pk])).status_code, 404)
        link.share_stats = link.share_videos = link.share_physical = True
        link.save()
        page = self.client.get(reverse('profiles:view', args=['skater']))
        self.assertContains(page, '158')
        self.assertContains(page, 'Secret axel')
        self.assertContains(self.client.get(reverse('profiles:view', args=['skater']), {'tab': 'jumps'}),
                            'Statistics by jump')
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[private.pk])).status_code, 200)
        # спортсмен разорвал связь — доступа больше нет
        self.client.force_login(self.athlete)
        self.client.post(reverse('profiles:coach_respond', args=[link.pk, 'end']))
        self.client.force_login(self.coach)
        self.assertEqual(self.client.get(reverse('profiles:view', args=['skater'])).status_code, 404)
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[private.pk])).status_code, 404)

    def test_athlete_sets_sharing_on_accept(self):
        self._request(self.coach, 'skater')
        link = CoachLink.objects.get()
        self.client.force_login(self.athlete)
        self.client.post(reverse('profiles:coach_respond', args=[link.pk, 'accept']),
                         {f'l{link.pk}-share_profile': 'on', f'l{link.pk}-share_videos': 'on'})
        link.refresh_from_db()
        self.assertTrue(link.is_active and link.share_videos and not link.share_stats)

    def test_minor_needs_guardian_consent(self):
        p = self.athlete.profile
        p.birth_date = date.today().replace(year=date.today().year - 14)
        p.save()
        r = self._request(self.athlete, 'coachy')
        self.assertRedirects(r, reverse('profiles:guardian'), fetch_redirect_response=False)
        self.assertFalse(CoachLink.objects.exists())
        self._request(self.coach, 'skater')
        self.assertFalse(CoachLink.objects.exists())
        self.client.force_login(self.athlete)
        self.client.post(reverse('profiles:guardian'), {'guardian_name': 'Dad', 'guardian_email': 'dad@example.com',
                                                        'confirm': 'on'})
        self.assertTrue(Profile.objects.get(user=self.athlete).restricted)
        Profile.objects.filter(user=self.athlete).update(age_verified_at=timezone.now(), guardian_verified_at=timezone.now())
        self._request(self.coach, 'skater')
        link = CoachLink.objects.get()
        self.client.force_login(self.athlete)
        self.client.post(reverse('profiles:coach_respond', args=[link.pk, 'accept']))
        link.refresh_from_db()
        self.assertEqual(link.status, 'accepted')
        # отзыв согласия завершает связи
        self.client.post(reverse('profiles:guardian'), {'action': 'revoke'})
        link.refresh_from_db()
        self.assertEqual(link.status, 'ended')

    def test_public_and_private_profiles(self):
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(reverse('profiles:view', args=['skater'])).status_code, 404)
        p = self.athlete.profile
        p.profile_visibility = 'public'
        p.height_cm = 170
        p.save()
        page = self.client.get(reverse('profiles:view', args=['skater']))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, '170')
        self.client.logout()
        self.assertEqual(self.client.get(reverse('profiles:view', args=['skater'])).status_code, 302)


@override_settings(MEDIA_ROOT=MEDIA)
class VideoPrivacyTests(TestCase):
    def setUp(self):
        self.owner = make_user('owner')
        self.other = make_user('other')

    def test_upload_by_user_sets_owner_and_profile_defaults(self):
        from analyzer.services import pipeline
        p = self.owner.profile
        p.rotation_direction = 'cw'
        p.save()
        self.client.force_login(self.owner)
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, 'value="cw" selected')
        with mock.patch.object(pipeline, 'start_processing'), mock.patch('analyzer.services.ffmpeg.probe', return_value=mock.Mock(fps=30, frame_count=30, width=320, height=240, duration=1.0)):
            r = self.client.post(reverse('analyzer:list'), {
                'title': 'Mine', 'rotation_direction': 'cw', 'visibility': 'private',
                'slowmo_factor': 4, 'interpolation': 'mci',
                'authorized_video': 'on', 'original': SimpleUploadedFile('j.mp4', b'\x00\x00\x00\x18ftypisom', content_type='video/mp4')})
        self.assertEqual(r.status_code, 302)
        v = Video.objects.get()
        self.assertEqual((v.owner, v.visibility, v.athlete.name), (self.owner, 'private', '@owner'))

    def test_private_video_hidden_from_others(self):
        v = make_video(self.owner, 'private', title='Hidden jump')
        make_report(v)
        urls = [reverse('analyzer:detail', args=[v.pk]), reverse('analyzer:status', args=[v.pk]),
                reverse('analyzer:compare', args=[v.pk]), reverse('analyzer:edit', args=[v.pk]),
                reverse('analyzer:delete', args=[v.pk])]
        for client_user in (None, self.other):
            c = Client()
            if client_user:
                c.force_login(client_user)
            for url in urls:
                self.assertEqual(c.get(url).status_code, 404, url)
            self.assertNotContains(c.get(reverse('analyzer:list')), 'Hidden jump')
            self.assertEqual(c.post(reverse('analyzer:note_create', args=[v.pk]), {'text': 'x'}).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[v.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse('analyzer:list')), 'Hidden jump')

    def test_public_owned_video_read_only_for_others(self):
        v = make_video(self.owner, 'public')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[v.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('analyzer:edit', args=[v.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('analyzer:delete', args=[v.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('analyzer:note_create', args=[v.pk]), {'text': 'x'}).status_code, 403)
        self.assertTrue(Video.objects.filter(pk=v.pk).exists())

    def test_legacy_video_is_staff_only(self):
        v = make_video(None, 'public')
        for user in (None, self.other):
            if user:
                self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('analyzer:edit', args=[v.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse('analyzer:note_create', args=[v.pk]), {'text': 'x'}).status_code, 404)
        self.assertFalse(CoachNote.objects.filter(video=v).exists())
        staff = User.objects.create_superuser('admin', 'admin@example.com', PASSWORD)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse('analyzer:detail', args=[v.pk])).status_code, 200)

    def test_media_files_of_private_video(self):
        from analyzer import media_serve
        v = make_video(self.owner, 'private')
        name = v.original.name
        rf = RequestFactory()
        req = rf.get('/media/' + name)
        from django.contrib.auth.models import AnonymousUser
        req.user = AnonymousUser()
        from django.http import Http404
        with self.assertRaises(Http404):
            media_serve.serve(req, name, document_root=MEDIA)
        req.user = self.owner
        self.assertEqual(media_serve.serve(req, name, document_root=MEDIA).status_code, 200)

    def test_cannot_claim_another_users_athlete_name(self):
        from analyzer.services import pipeline
        self.owner.profile.get_athlete()
        self.client.force_login(self.other)
        with mock.patch.object(pipeline, 'start_processing'), mock.patch('analyzer.services.ffmpeg.probe', return_value=mock.Mock(fps=30, frame_count=30, width=320, height=240, duration=1.0)):
            r = self.client.post(reverse('analyzer:list'), {
                'title': 'Sneaky', 'athlete_name': '@OWNER', 'rotation_direction': 'auto', 'visibility': 'private',
                'slowmo_factor': 4, 'interpolation': 'mci',
                'authorized_video': 'on', 'original': SimpleUploadedFile('j.mp4', b'\x00\x00\x00\x18ftypisom', content_type='video/mp4')})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Video.objects.exists())

    def test_assistant_cannot_attach_foreign_private_video(self):
        from analyzer import assistant
        v = make_video(self.owner, 'private')
        make_report(v)
        self.client.force_login(self.other)
        with mock.patch.object(assistant, 'ask', return_value={'text': 'ok'}) as ask:
            r = self.client.post(reverse('analyzer:assistant_send'), json.dumps({'text': 'hi', 'attach_video': v.pk, 'allow_external_ai': True}),
                             content_type='application/json')
        self.assertEqual(r.status_code, 404)
        ask.assert_not_called()

    def test_history_hides_private_attempts_of_same_athlete(self):
        athlete = self.owner.profile.get_athlete()
        public = make_video(self.owner, 'public', title='Open', athlete=athlete)
        make_video(self.owner, 'private', title='Closed one', athlete=athlete)
        self.client.force_login(self.other)
        page = self.client.get(reverse('analyzer:detail', args=[public.pk]), {'tab': 'history'})
        self.assertNotContains(page, 'Closed one')


@override_settings(MEDIA_ROOT=MEDIA)
class StatsTests(TestCase):
    def setUp(self):
        self.user = make_user('stat')
        self.client.force_login(self.user)

    def test_empty_states(self):
        page = self.client.get(reverse('profiles:home'))
        self.assertContains(page, 'No videos yet')
        self.assertContains(self.client.get(reverse('profiles:home'), {'tab': 'overview'}), 'No analysed jumps yet')
        for tab in ('videos', 'jumps', 'history', 'goals', 'bogus'):
            self.assertEqual(self.client.get(reverse('profiles:home'), {'tab': tab}).status_code, 200)
        self.assertEqual(stats.summary(self.user)['clean_rate'], None)
        self.assertEqual(stats.achievements([]), [])

    def test_real_numbers(self):
        specs = [('2A', 'errors', '1.80', ['two_foot']), ('2A', 'clean', '3.30', []),
                 ('2A', 'errors', '2.10', ['two_foot']), ('3T', 'perfect', '4.20', []),
                 ('2A', 'clean', '3.50', [])]
        for i, (code, verdict, total, errs) in enumerate(specs):
            make_report(make_video(self.user, title=f'v{i}'), code, verdict, total, errs)
        make_report(make_video(self.user, title='nothing'), '', 'no_jump', '0')
        make_report(make_video(self.other_user(), title='foreign'), '2A', 'clean', '9.99')
        rows = stats.attempts_for(self.user)
        s = stats.summary(self.user, rows)
        self.assertEqual((s['jumps'], s['clean'], s['clean_rate']), (5, 3, 60))
        by = {j['code']: j for j in stats.by_jump(rows)}
        self.assertEqual(by['2A']['attempts'], 4)
        self.assertEqual(by['2A']['best'], 3.5)
        self.assertEqual(stats.recurring_errors(rows)[0]['code'], 'two_foot')
        keys = {a['key'] for a in stats.achievements(rows)}
        self.assertTrue({'first_analysis', 'first_clean', 'first_perfect', 'first_triple', 'first_axel'} <= keys)
        self.assertNotIn('clean_streak', keys)
        Video.objects.update(status='done')
        page = self.client.get(reverse('profiles:home'))
        # плитки: только свои видео, метки из анализа (ИИ — со знаком «?»), «—» без прыжка
        self.assertContains(page, 'class="sk-tile"', count=6)
        self.assertContains(page, '>2A?<', count=4)
        self.assertContains(page, '>3T?<', count=1)
        self.assertContains(page, '>—<', count=1)
        self.assertNotContains(page, 'foreign')
        # арсенал — прыжки с чистыми попытками
        self.assertContains(page, 'class="sk-jump ok"', count=2)
        page = self.client.get(reverse('profiles:home'), {'tab': 'overview'})
        self.assertContains(page, 'role="img"', count=2)     # динамика + повторяющиеся ошибки
        self.assertNotContains(page, '9.99')
        self.assertContains(self.client.get(reverse('profiles:home'), {'tab': 'jumps'}), 'Statistics by jump')

    def test_goal_progress_counts_only_after_creation(self):
        before = make_video(self.user)
        make_report(before, '2A', 'clean')
        Video.objects.filter(pk=before.pk).update(created_at=timezone.now() - timedelta(days=1))
        goal = TrainingGoal.objects.create(user=self.user, title='Five 2A', jump='2A', target_clean=2)
        make_report(make_video(self.user), '2A', 'errors')
        make_report(make_video(self.user), '2A', 'clean')
        rows = stats.attempts_for(self.user)
        prog = stats.goal_progress(goal, rows)
        self.assertEqual((prog['attempts'], prog['clean'], prog['percent']), (2, 1, 50))

    def test_goal_crud(self):
        r = self.client.post(reverse('profiles:goal_add'), {'goal-title': 'Clean 2A', 'goal-jump': '2A',
                                                            'goal-target_clean': '5'})
        self.assertEqual(r.status_code, 302)
        g = TrainingGoal.objects.get()
        self.client.post(reverse('profiles:goal_status', args=[g.pk]), {'action': 'achieved'})
        g.refresh_from_db()
        self.assertEqual(g.status, 'achieved')
        self.client.post(reverse('profiles:goal_add'), {'goal-title': 'Bad', 'goal-target_clean': '5'})
        self.assertEqual(TrainingGoal.objects.count(), 1)       # число без прыжка — ошибка
        other = make_user('intruder')
        self.client.force_login(other)
        self.assertEqual(self.client.post(reverse('profiles:goal_status', args=[g.pk]), {'action': 'delete'}).status_code, 404)
        self.assertEqual(self.client.get(reverse('profiles:goal_edit', args=[g.pk])).status_code, 404)

    def other_user(self):
        return make_user('foreigner')


@override_settings(MEDIA_ROOT=MEDIA)
class AIContextTests(TestCase):
    def setUp(self):
        self.user = make_user('ai', birth_date=date(1990, 5, 1), height_cm=181, weight_kg=77,
                              city='Secret City', discipline='singles', rank='cms', learning_jumps=['3Lz'])
        self.user.first_name, self.user.last_name = 'Private', 'Person'
        self.user.save()

    def test_nothing_shared_by_default(self):
        self.assertIsNone(ai_context.build(self.user))

    def test_only_allowed_sections_and_no_personal_data(self):
        p = self.user.profile
        p.ai_use_profile = p.ai_use_goals = True
        p.save()
        TrainingGoal.objects.create(user=self.user, title='Land 3Lz', jump='3Lz', target_clean=3)
        data = json.loads(ai_context.build(self.user))
        self.assertEqual(data['shared_sections'], ['sport_profile', 'goals'])
        self.assertNotIn('statistics', data)
        self.assertEqual(data['sport_profile']['learning_jumps'], ['3Lz'])
        blob = json.dumps(data)
        for secret in ('1990', '181', '77', 'Secret City', 'Private', 'Person', 'ai@example.com'):
            self.assertNotIn(secret, blob)

    def test_stats_and_coach_notes_with_gaps(self):
        p = self.user.profile
        p.ai_use_stats = p.ai_use_coach_notes = True
        p.save()
        data = json.loads(ai_context.build(self.user))
        self.assertIn('no analysed jumps yet', data['data_gaps'])
        self.assertIn('no coach comments', data['data_gaps'])
        coach = make_user('tutor', role='coach')
        CoachLink.objects.create(athlete=self.user, coach=coach, initiated_by=coach, status='accepted')
        v = make_video(self.user)
        make_report(v, '3Lz', 'errors', '2.0', ['step_out'])
        CoachNote.objects.create(video=v, author=coach, text='Keep the free arm closed')
        CoachNote.objects.create(video=v, author=make_user('rando'), text='Random opinion')
        data = json.loads(ai_context.build(self.user))
        notes = [n['text'] for n in data['coach_comments']['items']]
        self.assertEqual(notes, ['Keep the free arm closed'])
        self.assertEqual(data['statistics']['analysed_jumps'], 1)

    def test_restricted_minor_gets_no_context(self):
        p = self.user.profile
        p.birth_date = date.today().replace(year=date.today().year - 12)
        p.ai_use_profile = True
        p.save()
        self.assertIsNone(ai_context.build(self.user))

    def test_chat_sends_profile_block_only_when_asked(self):
        from analyzer import assistant
        p = self.user.profile
        p.ai_use_profile = True
        p.save()
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('profiles:home')), 'assistant-attach-profile')
        captured = {}

        def fake(system, items):
            captured['items'] = items
            return {'role': 'assistant', 'text': 'ok'}
        with mock.patch.object(assistant, '_ask_anthropic', side_effect=fake), \
                mock.patch.object(assistant, 'provider', return_value='anthropic'):
            self.client.post(reverse('analyzer:assistant_send'), json.dumps({'text': 'hi', 'allow_external_ai': True}),
                             content_type='application/json')
            self.assertNotIn('profile', captured['items'][-1])
            self.client.session['assistant_last'] = 0
            s = self.client.session
            s['assistant_last'] = 0
            s.save()
            r = self.client.post(reverse('analyzer:assistant_send'),
                                 json.dumps({'text': 'advice?', 'attach_profile': True, 'allow_external_ai': True}),
                                 content_type='application/json')
        self.assertTrue(r.json()['with_profile'])
        self.assertIn('sport_profile', captured['items'][-1]['profile'])
        msgs = assistant._api_messages(captured['items'])
        self.assertTrue(msgs[-1]['content'].startswith('<skater_profile>'))
        self.assertIn('<skater_profile>', assistant.SYSTEM_PROMPT)


@override_settings(MEDIA_ROOT=MEDIA)
class NotificationTests(TestCase):
    def test_analysis_finished(self):
        u = make_user('note')
        v = make_video(u, status='done')
        notify.analysis_finished(v)
        n = Notification.objects.get(user=u)
        self.assertEqual(n.kind, 'analysis_done')
        self.client.force_login(u)
        page = self.client.get(reverse('profiles:notifications'))
        self.assertContains(page, 'is ready')
        r = self.client.get(reverse('profiles:notification_open', args=[n.pk]))
        self.assertRedirects(r, reverse('analyzer:detail', args=[v.pk]), fetch_redirect_response=False)
        self.assertIsNotNone(Notification.objects.get(pk=n.pk).read_at)
        self.client.force_login(make_user('peeker'))
        self.assertEqual(self.client.get(reverse('profiles:notification_open', args=[n.pk])).status_code, 404)

    def test_settings_respected_and_email(self):
        u = make_user('quiet', notify_analysis_inapp=False, notify_analysis_email=True)
        notify.analysis_finished(make_video(u, status='failed', title='Broken'))
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Broken', mail.outbox[0].body)

    def test_guest_video_no_notification(self):
        notify.analysis_finished(make_video(None, status='done'))
        self.assertFalse(Notification.objects.exists())

    def test_mark_all_read(self):
        u = make_user('reader')
        notify.send(u, 'coach_request', {'name': 'X'})
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse('analyzer:list')), 'nav-badge')
        self.client.post(reverse('profiles:notifications_read'))
        self.assertFalse(Notification.objects.filter(read_at__isnull=True).exists())


@override_settings(MEDIA_ROOT=MEDIA)
class AccountTests(TestCase):
    def setUp(self):
        self.user = make_user('leaver')
        self.client.force_login(self.user)

    def test_export_contains_only_own_data(self):
        make_video(self.user, title='My clip')
        make_video(make_user('neighbour'), title='Their clip')
        r = self.client.get(reverse('profiles:export'))
        data = json.loads(r.content)
        self.assertEqual(data['account']['username'], 'leaver')
        self.assertEqual([v['title'] for v in data['videos']], ['My clip'])
        self.assertIn('attachment', r['Content-Disposition'])

    def test_delete_account_removes_videos_and_files(self):
        v = make_video(self.user)
        path = Path(v.original.path)
        self.assertTrue(path.exists())
        r = self.client.post(reverse('profiles:delete'), {'confirm_username': 'wrong', 'password': PASSWORD})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse('profiles:delete'), {'confirm_username': 'leaver', 'password': 'bad'})
        self.assertTrue(User.objects.filter(username='leaver').exists())
        r = self.client.post(reverse('profiles:delete'), {'confirm_username': 'leaver', 'password': PASSWORD})
        self.assertRedirects(r, reverse('analyzer:list'), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(username='leaver').exists())
        self.assertFalse(Video.objects.exists())
        self.assertFalse(path.exists())
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_last_superuser_protected(self):
        admin = User.objects.create_superuser('root', 'r@example.com', PASSWORD)
        self.client.force_login(admin)
        self.client.post(reverse('profiles:delete'), {'confirm_username': 'root', 'password': PASSWORD})
        self.assertTrue(User.objects.filter(username='root').exists())


@override_settings(MEDIA_ROOT=MEDIA)
class SecurityTests(TestCase):
    POST_ONLY = ['profiles:avatar_upload', 'profiles:avatar_remove', 'profiles:coach_request',
                 'profiles:goal_add', 'profiles:notifications_read']

    def test_login_required_everywhere(self):
        names = ['profiles:home', 'profiles:settings', 'profiles:coaching', 'profiles:notifications',
                 'profiles:onboarding', 'profiles:export', 'profiles:delete', 'profiles:guardian']
        for name in names + self.POST_ONLY:
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn(reverse('account_login'), r['Location'])

    def test_post_only_and_csrf(self):
        u = make_user('csrf')
        self.client.force_login(u)
        for name in self.POST_ONLY:
            self.assertEqual(self.client.get(reverse(name)).status_code, 405, name)
        c = Client(enforce_csrf_checks=True)
        c.force_login(u)
        self.assertEqual(c.post(reverse('profiles:settings'), {'tab': 'privacy'}).status_code, 403)
        self.assertEqual(c.post(reverse('profiles:delete'), {'confirm_username': 'csrf'}).status_code, 403)

    def test_header_shows_profile_link(self):
        u = make_user('menu')
        self.client.force_login(u)
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, reverse('profiles:home'))
        self.assertContains(page, reverse('profiles:notifications'))


class FollowTests(TestCase):
    def setUp(self):
        self.ann = make_user('ann', profile_visibility='public')
        self.bob = make_user('bob', role='coach', profile_visibility='public')
        self.hidden = make_user('hidden')                          # приватный профиль (по умолчанию)

    def test_follow_notifies_and_counts(self):
        self.client.force_login(self.bob)
        r = self.client.post(reverse('profiles:follow', args=['ann']))
        self.assertEqual(r.status_code, 302)
        self.client.post(reverse('profiles:follow', args=['ann']))     # повтор — без дубля
        self.assertEqual(Follow.objects.filter(follower=self.bob, following=self.ann).count(), 1)
        note = Notification.objects.get(user=self.ann)
        self.assertEqual(note.kind, 'follow')
        self.assertEqual(Notification.objects.filter(user=self.ann).count(), 1)
        # в уведомлениях — кнопка «Подписаться в ответ», и она работает
        self.client.force_login(self.ann)
        page = self.client.get(reverse('profiles:notifications'))
        self.assertContains(page, 'started following you')
        self.assertContains(page, reverse('profiles:follow', args=['bob']))
        self.client.post(reverse('profiles:follow', args=['bob']))
        self.assertNotContains(self.client.get(reverse('profiles:notifications')),
                               reverse('profiles:follow', args=['bob']))
        # списки подписчиков и подписок
        page = self.client.get(reverse('profiles:followers', args=['ann']))
        self.assertContains(page, '@bob')
        self.assertContains(self.client.get(reverse('profiles:following', args=['ann'])), '@bob')
        home = self.client.get(reverse('profiles:home'))
        self.assertContains(home, reverse('profiles:followers', args=['ann']))
        # убрать подписчика, отписаться
        self.client.post(reverse('profiles:remove_follower', args=['bob']))
        self.assertFalse(Follow.objects.filter(follower=self.bob, following=self.ann).exists())
        self.client.post(reverse('profiles:unfollow', args=['bob']))
        self.assertFalse(Follow.objects.exists())

    def test_cannot_follow_private_minor_or_self_and_get_only(self):
        self.client.force_login(self.ann)
        self.assertEqual(self.client.get(reverse('profiles:follow', args=['bob'])).status_code, 405)
        self.assertEqual(self.client.post(reverse('profiles:follow', args=['hidden'])).status_code, 404)
        self.assertEqual(self.client.post(reverse('profiles:follow', args=['ann'])).status_code, 404)
        kid = make_user('kid', profile_visibility='public',
                        birth_date=date.today() - timedelta(days=365 * 12))
        self.assertEqual(self.client.post(reverse('profiles:follow', args=['kid'])).status_code, 404)
        self.assertEqual(self.client.get(reverse('profiles:followers', args=['hidden'])).status_code, 404)
        self.assertFalse(Follow.objects.exists())

    def test_coach_link_allows_follow_of_private_profile(self):
        CoachLink.objects.create(athlete=self.hidden, coach=self.bob, initiated_by=self.bob, status='accepted')
        self.client.force_login(self.hidden)                   # спортсмен видит своего тренера
        self.client.post(reverse('profiles:follow', args=['bob']))
        self.client.force_login(self.bob)
        self.client.post(reverse('profiles:follow', args=['hidden']))
        self.assertEqual(Follow.objects.count(), 2)


class MessengerTests(TestCase):
    def setUp(self):
        self.ann = make_user('ann', profile_visibility='public')
        self.bob = make_user('bob', role='coach', profile_visibility='public')
        self.hidden = make_user('hidden')

    def test_send_read_and_poll(self):
        self.client.force_login(self.bob)
        url = reverse('chat:thread', args=['ann'])
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(url, {'text': '  Hi Ann <b>!</b> '})
        self.assertRedirects(r, url, fetch_redirect_response=False)
        r = self.client.post(url, {'text': 'Second'}, HTTP_X_REQUESTED_WITH='fetch')
        self.assertTrue(r.json()['ok'])
        self.assertEqual(Message.objects.count(), 2)
        self.assertEqual(Message.objects.first().text, 'Hi Ann <b>!</b>')
        self.assertEqual(self.client.post(url, {'text': ''}, HTTP_X_REQUESTED_WITH='fetch').status_code, 400)
        self.assertEqual(self.client.post(url, {'text': 'x' * 2001}, HTTP_X_REQUESTED_WITH='fetch').status_code, 400)
        # получатель: счётчик непрочитанных, список бесед, прочтение
        self.client.force_login(self.ann)
        self.assertContains(self.client.get(reverse('analyzer:list')), 'nav-count')
        inbox = self.client.get(reverse('chat:inbox'))
        self.assertContains(inbox, 'Second')
        self.assertContains(inbox, 'class="sk-unread"')
        page = self.client.get(reverse('chat:thread', args=['bob']))
        self.assertContains(page, 'Hi Ann &lt;b&gt;!&lt;/b&gt;')      # текст экранирован
        self.assertFalse(Message.objects.filter(read_at__isnull=True).exists())
        first = Message.objects.first()
        data = self.client.get(reverse('chat:poll', args=['bob']), {'after': first.pk}).json()
        self.assertEqual([m['text'] for m in data['messages']], ['Second'])
        self.assertFalse(data['messages'][0]['mine'])

    def test_permissions(self):
        self.client.force_login(self.ann)
        # приватный профиль без связи — 404, сообщение не создаётся
        self.assertEqual(self.client.get(reverse('chat:thread', args=['hidden'])).status_code, 404)
        self.assertEqual(self.client.post(reverse('chat:thread', args=['hidden']), {'text': 'hi'}).status_code, 404)
        # получатель закрыл сообщения
        Profile.objects.filter(user=self.bob).update(messages_from='nobody')
        r = self.client.post(reverse('chat:thread', args=['bob']), {'text': 'hi'}, HTTP_X_REQUESTED_WITH='fetch')
        self.assertEqual(r.status_code, 404)
        # «только те, на кого я подписан»
        Profile.objects.filter(user=self.bob).update(messages_from='following')
        self.assertEqual(self.client.get(reverse('chat:thread', args=['bob'])).status_code, 404)
        Follow.objects.create(follower=self.bob, following=self.ann)
        self.assertEqual(self.client.post(reverse('chat:thread', args=['bob']), {'text': 'hi'}).status_code, 302)
        # приватный, но сам написал первым — можно ответить
        self.client.force_login(self.hidden)
        self.client.post(reverse('chat:thread', args=['ann']), {'text': 'hello from hidden'})
        self.client.force_login(self.ann)
        r = self.client.post(reverse('chat:thread', args=['hidden']), {'text': 'reply'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Message.objects.filter(sender=self.ann).count(), 2)
        # чужие беседы не читаются через poll
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('chat:poll', args=['hidden'])).json(), {'messages': []})
        # несовершеннолетний без согласия — переписки нет
        kid = make_user('kid', profile_visibility='public', birth_date=date.today() - timedelta(days=365 * 12))
        self.assertEqual(self.client.get(reverse('chat:thread', args=['kid'])).status_code, 404)

    def test_search_and_rate_limit(self):
        self.client.force_login(self.ann)
        page = self.client.get(reverse('chat:inbox'), {'q': 'b'})
        self.assertContains(page, '@bob')
        self.assertNotContains(self.client.get(reverse('chat:inbox'), {'q': 'hid'}), '@hidden')
        url = reverse('chat:thread', args=['bob'])
        for i in range(20):
            self.client.post(url, {'text': f'm{i}'})
        r = self.client.post(url, {'text': 'too many'}, HTTP_X_REQUESTED_WITH='fetch')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Message.objects.count(), 20)

    def test_navigation_and_reference(self):
        self.client.force_login(self.ann)
        page = self.client.get(reverse('analyzer:list'))
        self.assertContains(page, reverse('chat:inbox'))
        self.assertNotContains(page, 'href="' + reverse('analyzer:errors') + '"')   # справочник — в статистике
        stats_page = self.client.get(reverse('profiles:home'), {'tab': 'overview'})
        self.assertContains(stats_page, 'Reference: errors and advice')
        self.assertContains(stats_page, reverse('analyzer:errors'))
        self.assertEqual(self.client.get(reverse('analyzer:errors')).status_code, 200)


class FeedVisibilityTests(TestCase):
    def setUp(self):
        self.ann = make_user('ann', profile_visibility='public')
        self.bob = make_user('bob', role='coach', profile_visibility='public')
        self.eve = make_user('eve', profile_visibility='public')
        self.v_public = make_video(self.ann, 'public', title='Ann public', status='done')
        self.v_followers = make_video(self.ann, 'followers', title='Ann followers', status='done')
        self.v_private = make_video(self.ann, 'private', title='Ann private', status='done')
        for v in (self.v_public, self.v_followers, self.v_private):
            make_report(v)

    def _detail(self, video):
        return self.client.get(reverse('analyzer:detail', args=[video.pk])).status_code

    def test_three_levels_of_visibility(self):
        from analyzer.permissions import visible_videos
        self.client.force_login(self.bob)
        self.assertEqual([self._detail(v) for v in (self.v_public, self.v_followers, self.v_private)],
                         [200, 404, 404])
        Follow.objects.create(follower=self.bob, following=self.ann)
        self.assertEqual([self._detail(v) for v in (self.v_public, self.v_followers, self.v_private)],
                         [200, 200, 404])
        self.assertEqual(set(visible_videos(self.bob).values_list('title', flat=True)),
                         {'Ann public', 'Ann followers'})
        # гость видит только публичное
        self.client.logout()
        self.assertEqual([self._detail(v) for v in (self.v_public, self.v_followers)], [200, 404])

    def test_hidden_viewer_sees_nothing_and_is_not_told(self):
        Follow.objects.create(follower=self.bob, following=self.ann)
        self.client.force_login(self.ann)
        page = self.client.get(reverse('profiles:hidden_viewers'))
        self.assertContains(page, '@bob')                     # подписчик — в списке для выбора
        self.client.post(reverse('profiles:hidden_viewers'), {'username': 'BOB', 'action': 'hide'})
        self.assertTrue(HiddenViewer.objects.filter(owner=self.ann, viewer=self.bob).exists())
        self.assertFalse(Notification.objects.filter(user=self.bob).exists())
        self.client.force_login(self.bob)
        self.assertEqual([self._detail(v) for v in (self.v_public, self.v_followers)], [404, 404])
        self.assertNotContains(self.client.get(reverse('social:feed')), 'Ann followers')
        self.assertNotContains(self.client.get(reverse('social:explore')), 'Ann public')
        profile_page = self.client.get(reverse('profiles:view', args=['ann']))
        self.assertNotContains(profile_page, 'Ann public')
        # тренер с разрешением на видео сохраняет доступ
        CoachLink.objects.create(athlete=self.ann, coach=self.bob, initiated_by=self.bob, status='accepted',
                                 share_videos=True)
        self.assertEqual(self._detail(self.v_private), 200)
        # вернуть доступ
        self.client.force_login(self.ann)
        self.client.post(reverse('profiles:hidden_viewers'), {'username': 'bob', 'action': 'show'})
        self.assertFalse(HiddenViewer.objects.exists())

    def test_feed_and_explore(self):
        self.client.force_login(self.eve)
        # видео «для всех» — в ленте у всех, даже без подписки; «для подписчиков» и личные — нет
        page = self.client.get(reverse('social:feed'))
        self.assertContains(page, 'Ann public')
        self.assertNotContains(page, 'Ann followers')
        self.assertNotContains(page, 'Ann private')
        self.assertContains(page, reverse('profiles:follow', args=['ann']))   # подсказка «кого добавить»
        self.client.post(reverse('profiles:follow', args=['ann']))
        page = self.client.get(reverse('social:feed'))
        self.assertContains(page, 'Ann public')
        self.assertContains(page, 'Ann followers')
        self.assertNotContains(page, 'Ann private')
        self.assertNotContains(page, reverse('profiles:follow', args=['ann']))
        # пустая лента — когда публичных видео нет и подписки ничего не дали
        Video.objects.filter(owner=self.ann).update(visibility='private')
        self.assertContains(self.client.get(reverse('social:feed')), 'No new jumps yet')
        Video.objects.filter(pk=self.v_public.pk).update(visibility='public')
        Video.objects.filter(pk=self.v_followers.pk).update(visibility='followers')
        make_video(self.eve, 'public', title='Eve own', status='done')
        explore = self.client.get(reverse('social:explore'))
        self.assertContains(explore, '@ann')
        self.assertNotContains(explore, 'Eve own')            # свои — в профиле, не в обзоре
        self.assertNotContains(explore, 'Ann followers')      # только публичные
        self.assertContains(self.client.get(reverse('social:explore'), {'q': 'bo'}), '@bob')
        self.assertContains(self.client.get(reverse('social:explore'), {'jump': '2A'}), 'sk-tile')
        self.assertNotContains(self.client.get(reverse('social:explore'), {'jump': '3Lz'}), 'class="sk-tile"')
        self.assertEqual(self.client.get(reverse('social:feed'), {'page': 'x'}).status_code, 200)

    def test_upload_page_and_followers_choice(self):
        self.client.force_login(self.eve)
        page = self.client.get(reverse('analyzer:upload'))
        self.assertContains(page, 'id="upload-form"')
        self.assertNotContains(page, 'value="followers"')
        kid = make_user('kid', birth_date=date.today() - timedelta(days=365 * 12))
        self.client.force_login(kid)
        self.assertEqual(self.client.get(reverse('analyzer:upload')).status_code, 302)
