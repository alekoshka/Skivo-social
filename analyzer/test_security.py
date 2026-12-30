"""Regression tests for the pilot's security boundaries."""
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from . import assistant, media_serve
from .models import Video
from .security import take_quota
from .tests import _verified_user


class PilotSecurityTests(TestCase):
    def test_guest_cannot_upload_from_either_route(self):
        for route in ('analyzer:upload', 'analyzer:list'):
            response = self.client.post(reverse(route), {'original': SimpleUploadedFile('x.mp4', b'fake')})
            self.assertIn(response.status_code, (302, 403))
        self.assertFalse(Video.objects.exists())

    def test_unknown_age_blocks_upload_and_ai(self):
        from django.contrib.auth.models import User
        user = User.objects.create_user('unreviewed')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('analyzer:upload')).status_code, 302)
        with mock.patch.object(assistant, 'ask') as ask:
            r = self.client.post(reverse('analyzer:assistant_send'),
                                 json.dumps({'text': 'Hi', 'allow_external_ai': True}),
                                 content_type='application/json')
            self.assertEqual(r.status_code, 403)
            ask.assert_not_called()

    def test_ai_needs_explicit_permission(self):
        user = _verified_user()
        self.client.force_login(user)
        with mock.patch.object(assistant, 'ask') as ask:
            for payload in ({'text': 'Hi'}, {'text': 'Hi', 'allow_external_ai': 'true'}):
                r = self.client.post(reverse('analyzer:assistant_send'), json.dumps(payload),
                                     content_type='application/json')
                self.assertEqual(r.status_code, 403)
                self.assertEqual(r.json()['error'], 'consent_required')
            ask.assert_not_called()

    def test_orphan_media_does_not_leak_to_authenticated_user(self):
        user = _verified_user()
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            path = Path(directory) / 'videos' / 'unregistered.mp4'
            path.parent.mkdir()
            path.write_bytes(b'private')
            request = RequestFactory().get('/media/videos/unregistered.mp4')
            request.user = user
            with self.assertRaises(Http404):
                media_serve.serve(request, 'videos/unregistered.mp4', document_root=directory)

    def test_fake_video_upload_rejected(self):
        user = _verified_user()
        self.client.force_login(user)
        with mock.patch('analyzer.services.ffmpeg.probe') as probe:
            response = self.client.post(reverse('analyzer:upload'), {
                'title': 'Fake', 'rotation_direction': 'auto', 'visibility': 'private',
                'slowmo_factor': 4, 'interpolation': 'mci', 'authorized_video': 'on',
                'original': SimpleUploadedFile('x.mp4', b'not a video', content_type='video/mp4'),
            })
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Video.objects.exists())
            probe.assert_not_called()

    def test_quota_is_per_account_not_session(self):
        user = _verified_user()
        self.assertTrue(take_quota(user, 'test', 3600, 2, 10))
        other_client = Client()
        other_client.force_login(user)
        self.assertTrue(take_quota(user, 'test', 3600, 2, 10))
        self.assertFalse(take_quota(user, 'test', 3600, 2, 10))
