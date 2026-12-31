import io
import json
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from . import photo_engine, photo_services, photo_worker
from .models import PhotoProject

SETTINGS = {
    'colorize': {'enabled': True, 'strength': 80},
    'denoise': {'enabled': True, 'strength': 60, 'mode': 'faithful'},
    'upscale': {'enabled': True, 'scale': 2, 'mode': 'fast'},
}


def image_upload(name='old.jpg', size=(1200, 800), fmt='JPEG'):
    buffer = io.BytesIO()
    Image.new('L', size, 128).convert('RGB').save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/jpeg')


def fake_pipeline(image, options, progress, max_output_pixels=None, log=None):
    progress(1.0)
    width, height = image.size
    return image.resize((width * 2, height * 2)), ['stub']


class PhotoRestoreTestCase(TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()
        override = override_settings(FILE_STORAGE_ROOT=self.tempdir, FILESHARE_TTL_HOURS=48)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.tempdir, True)
        self.customer = User.objects.create_user('casey', password='x', is_staff=True)
        self.other = User.objects.create_user('morgan', password='x', is_staff=True)
        self.regular = User.objects.create_user('demo', password='x')
        self.client.force_login(self.customer)

    def create(self, user=None, **kwargs):
        return photo_services.create_project(user or self.customer, image_upload(**kwargs))

    def run_url(self, project, kind):
        return reverse('polls:restore_run', args=[project.pk, kind])

    def post_run(self, project, kind, options=SETTINGS):
        return self.client.post(
            self.run_url(project, kind), data=json.dumps({'settings': options}), content_type='application/json',
        )


class PhotoAccessTests(PhotoRestoreTestCase):
    def test_regular_user_sees_locked_page(self):
        self.client.force_login(self.regular)
        response = self.client.get(reverse('polls:restore'))
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'filestore/photo_restore_locked.html')

    def test_customer_page_renders_project(self):
        project = self.create()
        response = self.client.get(reverse('polls:restore'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current'], project)
        self.assertContains(response, 'restore-project')

    def test_other_customer_cannot_touch_project(self):
        project = self.create()
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse('polls:restore_status', args=[project.pk])).status_code, 404)
        self.assertEqual(self.post_run(project, 'preview').status_code, 404)
        self.assertEqual(self.client.get(reverse('polls:restore_file', args=[project.pk, 'original'])).status_code, 404)
        self.assertEqual(self.client.post(reverse('polls:restore_delete', args=[project.pk])).status_code, 404)
        self.assertTrue(PhotoProject.objects.filter(pk=project.pk).exists())


class PhotoUploadTests(PhotoRestoreTestCase):
    def test_upload_creates_folder_with_original_and_thumbnail(self):
        response = self.client.post(reverse('polls:restore_upload'), {'photo': image_upload()})
        project = PhotoProject.objects.get()
        self.assertRedirects(response, f'{reverse("polls:restore")}?project={project.pk}')
        self.assertEqual((project.width, project.height), (1200, 800))
        self.assertTrue(photo_services.file_path(project, 'original').is_file())
        with Image.open(photo_services.file_path(project, 'thumb')) as thumb:
            self.assertLessEqual(max(thumb.size), photo_services.THUMB_SIZE)
        self.assertGreater(project.expires_at, timezone.now() + timedelta(hours=47))

    def test_each_upload_gets_its_own_folder(self):
        first, second = self.create(), self.create()
        self.assertNotEqual(photo_services.project_dir(first), photo_services.project_dir(second))

    def test_rejects_non_image(self):
        bad = SimpleUploadedFile('fake.jpg', b'not an image', content_type='image/jpeg')
        self.client.post(reverse('polls:restore_upload'), {'photo': bad})
        self.assertFalse(PhotoProject.objects.exists())

    @override_settings(PHOTO_RESTORE_MAX_PROJECTS=2)
    def test_limit_blocks_new_project_and_offers_deletion(self):
        oldest = self.create()
        self.create()
        response = self.client.post(reverse('polls:restore_upload'), {'photo': image_upload()})
        self.assertRedirects(response, f'{reverse("polls:restore")}?limit=1', fetch_redirect_response=False)
        self.assertEqual(PhotoProject.objects.count(), 2)

        page = self.client.get(f'{reverse("polls:restore")}?limit=1')
        self.assertTrue(page.context['show_limit'])
        self.assertContains(page, reverse('polls:restore_delete', args=[oldest.pk]))

        self.client.post(reverse('polls:restore_delete', args=[oldest.pk]), {'next': 'limit'})
        self.client.post(reverse('polls:restore_upload'), {'photo': image_upload()})
        self.assertEqual(PhotoProject.objects.count(), 2)
        self.assertFalse(PhotoProject.objects.filter(pk=oldest.pk).exists())


class PhotoJobTests(PhotoRestoreTestCase):
    def test_invalid_settings_are_rejected(self):
        project = self.create()
        off = {key: dict(value, enabled=False) for key, value in SETTINGS.items()}
        self.assertEqual(self.post_run(project, 'preview', off).status_code, 400)
        bad_scale = dict(SETTINGS, upscale={'enabled': True, 'scale': 8, 'mode': 'fast'})
        self.assertEqual(self.post_run(project, 'preview', bad_scale).status_code, 400)

    @mock.patch.object(photo_engine, 'run_pipeline', side_effect=fake_pipeline)
    def test_preview_then_full_size_and_overwrite(self, pipeline):
        project = self.create()
        response = self.post_run(project, 'preview')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['preview']['busy'])

        project, kind = photo_services.next_job()
        self.assertEqual(kind, 'preview')
        photo_worker.process_job(project, kind)
        project.refresh_from_db()
        self.assertEqual(project.preview_status, PhotoProject.DONE)
        restored_thumb = photo_services.file_path(project, 'thumb_restored')
        with Image.open(photo_services.file_path(project, 'thumb')) as thumb, Image.open(restored_thumb) as image:
            self.assertEqual(image.size, (thumb.width * 2, thumb.height * 2))
        self.assertEqual(pipeline.call_args.kwargs['max_output_pixels'], None)

        self.post_run(project, 'full')
        project, kind = photo_services.next_job()
        self.assertEqual(kind, 'full')
        photo_worker.process_job(project, kind)
        project.refresh_from_db()
        self.assertEqual(project.full_status, PhotoProject.DONE)
        self.assertEqual((project.full_width, project.full_height), (2400, 1600))
        self.assertIsNotNone(pipeline.call_args.kwargs['max_output_pixels'])

        new_settings = dict(SETTINGS, colorize={'enabled': False, 'strength': 100})
        self.post_run(project, 'preview', new_settings)
        project, kind = photo_services.next_job()
        photo_worker.process_job(project, kind)
        project.refresh_from_db()
        self.assertEqual(project.preview_settings['colorize']['enabled'], False)
        kinds = [entry['kind'] for entry in photo_services.file_entries(project)]
        self.assertEqual(kinds, ['original', 'thumb', 'thumb_restored', 'restored'])

    @mock.patch.object(photo_engine, 'run_pipeline', side_effect=fake_pipeline)
    def test_newer_request_discards_stale_result(self, _pipeline):
        project = self.create()
        self.post_run(project, 'preview')
        project, kind = photo_services.next_job()
        request_number, _ = photo_services.claim(project, kind)
        self.post_run(project, 'preview', dict(SETTINGS, colorize={'enabled': False, 'strength': 0}))
        stored = photo_services.finish(project, kind, request_number, Image.new('RGB', (10, 10)), [])
        self.assertFalse(stored)
        project.refresh_from_db()
        self.assertEqual(project.preview_status, PhotoProject.QUEUED)

    @mock.patch.object(photo_engine, 'run_pipeline', side_effect=photo_engine.EngineUnavailable('Model missing'))
    def test_engine_failure_is_reported(self, _pipeline):
        project = self.create()
        self.post_run(project, 'preview')
        photo_worker.process_job(*photo_services.next_job())
        project.refresh_from_db()
        self.assertEqual(project.preview_status, PhotoProject.FAILED)
        self.assertIn('Model missing', project.preview_error)


class PhotoFileTests(PhotoRestoreTestCase):
    def test_download_and_delete(self):
        project = self.create()
        url = reverse('polls:restore_file', args=[project.pk, 'original'])
        response = self.client.get(f'{url}?download=1')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        b''.join(response.streaming_content)
        response.close()

        folder = photo_services.project_dir(project)
        self.client.post(reverse('polls:restore_delete', args=[project.pk]))
        self.assertFalse(folder.exists())
        self.assertFalse(PhotoProject.objects.exists())

    def test_expired_projects_are_purged(self):
        project = self.create()
        folder = photo_services.project_dir(project)
        PhotoProject.objects.filter(pk=project.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(photo_services.purge_expired_projects(), 1)
        self.assertFalse(folder.exists())
