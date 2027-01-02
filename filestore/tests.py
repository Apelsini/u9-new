import os
import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import services
from .models import DownloadLog, ShareLink, StoredFile


class FileStoreTestCase(TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()
        self.storage_override = override_settings(FILE_STORAGE_ROOT=self.tempdir, FILESHARE_TTL_HOURS=48)
        self.storage_override.enable()
        self.addCleanup(self._cleanup)

        self.customer = User.objects.create_user('casey', password='x', is_staff=True)
        self.customer2 = User.objects.create_user('morgan', password='x', is_staff=True)
        self.regular = User.objects.create_user('demo', password='x')
        self.client.force_login(self.customer)

    def _cleanup(self):
        self.storage_override.disable()
        shutil.rmtree(self.tempdir, ignore_errors=True)

    def upload(self, name='notes.txt', content=b'hello desk', user=None):
        user = user or self.customer
        upload = SimpleUploadedFile(name, content, content_type='text/plain')
        stored = services.save_upload(user, upload)
        link = services.create_share_link(stored)
        return stored, link


class AccessTests(FileStoreTestCase):
    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(reverse('polls:fileshare'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('auth:login'), response['Location'])

    def test_regular_user_is_locked_out(self):
        self.client.force_login(self.regular)
        response = self.client.get(reverse('polls:fileshare'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Customers only', status_code=403)

    def test_regular_user_cannot_upload(self):
        self.client.force_login(self.regular)
        upload = SimpleUploadedFile('notes.txt', b'x')
        response = self.client.post(reverse('polls:fileshare'), {'files': [upload]})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_customer_opens_page(self):
        response = self.client.get(reverse('polls:fileshare'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Drop a file on the desk')


class UploadTests(FileStoreTestCase):
    def test_upload_stores_in_username_folder_and_creates_short_link(self):
        upload = SimpleUploadedFile('press-kit.txt', b'release kit', content_type='text/plain')
        response = self.client.post(reverse('polls:fileshare'), {'files': [upload]})
        self.assertEqual(response.status_code, 302)

        stored = StoredFile.objects.get()
        self.assertEqual(stored.owner, self.customer)
        self.assertEqual(stored.original_name, 'press-kit.txt')
        self.assertTrue(stored.stored_name.startswith('casey/'))
        self.assertEqual(stored.size, len(b'release kit'))
        self.assertTrue(stored.auto_delete)
        self.assertAlmostEqual(
            (stored.expires_at - stored.created_at).total_seconds(), 48 * 3600, delta=2,
        )
        on_disk = services.stored_file_path(stored)
        self.assertTrue(on_disk.is_file())
        self.assertEqual(on_disk.read_bytes(), b'release kit')

        link = ShareLink.objects.get(stored_file=stored)
        self.assertEqual(len(link.token), services.TOKEN_LENGTH)
        self.assertRegex(link.token, r'^[0-9A-Za-z]+$')

    def test_upload_rejects_empty_and_oversized_files(self):
        empty = SimpleUploadedFile('empty.txt', b'')
        with override_settings(FILESHARE_MAX_UPLOAD_BYTES=4):
            big = SimpleUploadedFile('big.txt', b'0123456789')
            response = self.client.post(reverse('polls:fileshare'), {'files': [empty, big]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_page_lists_files_and_tokens(self):
        stored, link = self.upload('comic-scripts.txt')
        response = self.client.get(reverse('polls:fileshare'))
        self.assertContains(response, 'comic-scripts.txt')
        self.assertContains(response, f'u9.by/3/{link.token}')
        self.assertContains(response, 'Auto-delete: on')

    def test_delete_removes_file_and_link(self):
        stored, link = self.upload('gone.txt')
        disk_path = services.stored_file_path(stored)
        response = self.client.post(reverse('polls:fileshare_delete', args=[stored.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(StoredFile.objects.filter(pk=stored.pk).exists())
        self.assertFalse(disk_path.exists())
        gone = self.client.get(reverse('polls:fileshare_download', args=[link.token]))
        self.assertEqual(gone.status_code, 404)

    def test_only_owner_sees_and_touches_their_files(self):
        stored, _ = self.upload('mine.txt')
        self.client.force_login(self.customer2)
        response = self.client.get(reverse('polls:fileshare'))
        self.assertNotContains(response, 'mine.txt')

        toggle = self.client.post(reverse('polls:fileshare_toggle', args=[stored.pk]))
        delete = self.client.post(reverse('polls:fileshare_delete', args=[stored.pk]))
        self.assertEqual(toggle.status_code, 404)
        self.assertEqual(delete.status_code, 404)
        stored.refresh_from_db()
        self.assertTrue(stored.auto_delete)


class DownloadTests(FileStoreTestCase):
    def test_short_link_downloads_and_counts_ip(self):
        stored, link = self.upload('notes.txt', b'hello desk')
        url = reverse('polls:fileshare_download', args=[link.token])

        response = self.client.get(url, REMOTE_ADDR='203.0.113.24')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'hello desk')
        self.assertIn('attachment', response['Content-Disposition'])

        logs = DownloadLog.objects.filter(share_link=link)
        self.assertEqual(logs.count(), 1)
        self.assertEqual(logs.get().ip, '203.0.113.24')
        stored.refresh_from_db()
        self.assertEqual(stored.downloads_count, 1)

        self.client.get(url, REMOTE_ADDR='203.0.113.24')
        self.client.get(url, HTTP_X_FORWARDED_FOR='198.51.100.9, 10.0.0.1')
        stored.refresh_from_db()
        self.assertEqual(stored.downloads_count, 3)
        self.assertEqual(
            set(logs.values_list('ip', flat=True)),
            {'203.0.113.24', '198.51.100.9'},
        )

    def test_download_works_without_login(self):
        _, link = self.upload('public.txt', b'open')
        self.client.logout()
        response = self.client.get(reverse('polls:fileshare_download', args=[link.token]))
        self.assertEqual(response.status_code, 200)

    def test_unknown_token_returns_friendly_404(self):
        response = self.client.get(reverse('polls:fileshare_download', args=['missing1234']))
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, 'No file behind this link', status_code=404)

    def test_short_link_route_matches_u9_3_prefix(self):
        _, link = self.upload('notes.txt')
        path = reverse('polls:fileshare_download', args=[link.token])
        self.assertEqual(path, f'/3/{link.token}/')


class MediaPlayerTests(FileStoreTestCase):
    def test_shared_video_plays_with_byte_ranges_and_remains_deletable(self):
        stored, link = self.upload('trailer.mp4', b'\x00\xff\x80abcdefgh')
        self.client.logout()
        player = self.client.get(reverse('polls:fileshare_play', args=[link.token]))
        self.assertEqual(player.status_code, 200)
        self.assertContains(player, '<video')

        response = self.client.get(
            reverse('polls:fileshare_media_stream', args=[link.token]),
            HTTP_RANGE='bytes=2-5',
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(b''.join(response.streaming_content), b'\x80abc')
        self.assertEqual(response['Content-Range'], 'bytes 2-5/11')

        self.client.force_login(self.customer)
        deleted = self.client.post(reverse('polls:fileshare_delete', args=[stored.pk]))
        self.assertEqual(deleted.status_code, 302)
        self.assertEqual(self.client.get(reverse('polls:fileshare_play', args=[link.token])).status_code, 404)

    def test_non_media_file_has_no_player_route(self):
        _, link = self.upload('notes.txt')
        self.assertEqual(self.client.get(reverse('polls:fileshare_play', args=[link.token])).status_code, 404)


class ExpiryTests(FileStoreTestCase):
    def test_expired_file_is_deleted_on_download(self):
        stored, link = self.upload('notes.txt')
        StoredFile.objects.filter(pk=stored.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        disk_path = services.stored_file_path(stored)

        response = self.client.get(reverse('polls:fileshare_download', args=[link.token]))
        self.assertEqual(response.status_code, 410)
        self.assertContains(response, 'This file has expired', status_code=410)
        self.assertFalse(StoredFile.objects.filter(pk=stored.pk).exists())
        self.assertFalse(disk_path.exists())

    def test_toggle_off_keeps_file_past_its_old_expiry(self):
        stored, _ = self.upload('notes.txt')
        self.client.post(reverse('polls:fileshare_toggle', args=[stored.pk]))
        stored.refresh_from_db()
        self.assertFalse(stored.auto_delete)
        self.assertIsNone(stored.expires_at)

        # Simulate old expiry passing: file must survive the purge.
        StoredFile.objects.filter(pk=stored.pk).update(expires_at=timezone.now() - timedelta(days=7))
        self.client.post(reverse('polls:fileshare_toggle', args=[stored.pk]))
        stored.refresh_from_db()
        self.assertTrue(stored.auto_delete)
        self.assertGreater(stored.expires_at, timezone.now() + timedelta(hours=47))

    def test_toggle_off_then_purge_keeps_file(self):
        stored, _ = self.upload('kept.txt')
        services.set_auto_delete(stored, False)
        self.assertEqual(services.purge_expired_files(now=timezone.now() + timedelta(days=30)), 0)
        self.assertTrue(StoredFile.objects.filter(pk=stored.pk).exists())
        self.assertTrue(services.stored_file_path(stored).is_file())

    def test_purge_removes_expired_files_and_command_runs(self):
        expired, _ = self.upload('old.txt')
        kept, _ = self.upload('new.txt')
        StoredFile.objects.filter(pk=expired.pk).update(expires_at=timezone.now() - timedelta(minutes=5))
        expired_path = services.stored_file_path(expired)

        call_command('purge_expired_files')
        self.assertFalse(StoredFile.objects.filter(pk=expired.pk).exists())
        self.assertFalse(expired_path.exists())
        self.assertTrue(StoredFile.objects.filter(pk=kept.pk).exists())

    def test_page_visit_purges_expired_files(self):
        stored, _ = self.upload('old.txt')
        StoredFile.objects.filter(pk=stored.pk).update(expires_at=timezone.now() - timedelta(minutes=5))
        response = self.client.get(reverse('polls:fileshare'))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StoredFile.objects.filter(pk=stored.pk).exists())


class TokenTests(TestCase):
    def test_tokens_are_unique_short_hashes(self):
        tokens = {services.make_token(7, nonce=f'n{i}') for i in range(200)}
        self.assertEqual(len(tokens), 200)
        for token in tokens:
            self.assertEqual(len(token), services.TOKEN_LENGTH)
            self.assertRegex(token, r'^[0-9A-Za-z]+$')


class TorrentQueueTests(FileStoreTestCase):
    def create_job(self, name, user=None, status=None):
        from .models import TorrentJob

        user = user or self.customer
        source = services.save_upload(
            user,
            SimpleUploadedFile(f'{name}.torrent', b'torrent metadata'),
            namespace='torrent_source',
        )
        source.auto_delete = False
        source.expires_at = None
        source.save(update_fields=['auto_delete', 'expires_at'])
        return TorrentJob.objects.create(
            owner=user,
            source_file=source,
            name=name,
            status=status or TorrentJob.QUEUED,
            position=TorrentJob.objects.filter(owner=user).count() + 1,
        )

    def test_customer_page_and_upload_create_private_queue_item(self):
        from .models import TorrentJob

        response = self.client.post(reverse('polls:torrent_upload'), {
            'torrent': SimpleUploadedFile('seed.torrent', b'metadata', content_type='application/x-bittorrent'),
        })
        self.assertEqual(response.status_code, 302)
        job = TorrentJob.objects.get(owner=self.customer)
        self.assertEqual(job.name, 'seed')
        self.assertEqual(job.status, TorrentJob.QUEUED)
        self.assertEqual(job.source_file.namespace, 'torrent_source')
        self.assertFalse(job.source_file.auto_delete)
        self.assertIsNone(job.source_file.expires_at)
        self.assertEqual(self.client.get(reverse('polls:torrent')).status_code, 200)

    def test_regular_user_cannot_view_or_enqueue_torrents(self):
        self.client.force_login(self.regular)
        page = self.client.get(reverse('polls:torrent'))
        upload = self.client.post(reverse('polls:torrent_upload'), {
            'torrent': SimpleUploadedFile('seed.torrent', b'metadata'),
        })
        status = self.client.get(reverse('polls:torrent_status'))
        self.assertEqual(page.status_code, 403)
        self.assertEqual(upload.status_code, 403)
        self.assertEqual(status.status_code, 403)
        self.assertEqual(self.regular.torrent_jobs.count(), 0)

    def test_torrent_upload_rejects_wrong_extension_and_oversized_input(self):
        response = self.client.post(reverse('polls:torrent_upload'), {
            'torrent': SimpleUploadedFile('seed.txt', b'metadata'),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.customer.torrent_jobs.count(), 0)

        from .torrent_services import MAX_TORRENT_BYTES

        too_large = self.client.post(reverse('polls:torrent_upload'), {
            'torrent': SimpleUploadedFile('seed.torrent', b'x' * (MAX_TORRENT_BYTES + 1)),
        })
        self.assertEqual(too_large.status_code, 302)
        self.assertEqual(self.customer.torrent_jobs.count(), 0)

    def test_queue_order_is_owned_by_user_and_can_be_reordered(self):
        from .models import TorrentJob
        from .torrent_services import reorder_queue

        first = self.create_job('first')
        second = self.create_job('second')
        third = self.create_job('third')
        other = self.create_job('other', user=self.customer2)
        self.assertTrue(reorder_queue(self.customer, third, 'up'))
        self.assertEqual(
            list(TorrentJob.objects.filter(owner=self.customer).order_by('position').values_list('name', flat=True)),
            ['first', 'third', 'second'],
        )
        self.client.force_login(self.customer2)
        denied = self.client.post(reverse('polls:torrent_delete', args=[first.pk]))
        self.assertEqual(denied.status_code, 404)
        self.assertTrue(TorrentJob.objects.filter(pk=other.pk).exists())

    def test_private_torrent_archive_short_link_is_owner_only(self):
        stored = services.save_upload(
            self.customer,
            SimpleUploadedFile('release.zip', b'private archive'),
            namespace='torrent_delivery',
        )
        link = services.create_share_link(stored)
        url = reverse('polls:fileshare_download', args=[link.token])

        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.customer2)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.customer)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('polls:torrent'))

    def write_job_files(self, job, files):
        from .torrent_services import job_directory

        directory = job_directory(job)
        for relative, content in files.items():
            # libtorrent writes UTF-8 names regardless of Python's filesystem encoding.
            target = directory / os.fsdecode(relative.encode('utf-8'))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return directory

    def test_ready_job_lists_files_and_downloads_each_separately(self):
        from .models import TorrentJob

        job = self.create_job('bundle', status=TorrentJob.READY)
        directory = self.write_job_files(job, {
            'docs/readme.txt': b'hello',
            'music/song.mp3': b'mp3-bytes',
            '.hidden.parts': b'partial',
        })

        status = self.client.get(reverse('polls:torrent_status')).json()
        entry = next(item for item in status['jobs'] if item['id'] == job.pk)
        paths = [item['path'] for item in entry['files']]
        self.assertEqual(paths, ['docs/readme.txt', 'music/song.mp3'])
        self.assertIsNone(next(f for f in entry['files'] if f['path'] == 'docs/readme.txt')['play_url'])
        self.assertTrue(next(f for f in entry['files'] if f['path'] == 'music/song.mp3')['play_url'])

        url = reverse('polls:torrent_file', args=[job.pk])
        response = self.client.get(url, {'path': 'music/song.mp3'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(b''.join(response.streaming_content), b'mp3-bytes')
        self.assertTrue(TorrentJob.objects.filter(pk=job.pk).exists())

        self.assertEqual(self.client.get(url, {'path': '../../etc/passwd'}).status_code, 404)
        self.assertEqual(self.client.get(url, {'path': '/etc/passwd'}).status_code, 404)
        self.client.force_login(self.customer2)
        self.assertEqual(self.client.get(url, {'path': 'music/song.mp3'}).status_code, 404)

        self.client.force_login(self.customer)
        self.client.post(reverse('polls:torrent_delete', args=[job.pk]))
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(directory.exists())

    def test_expired_ready_jobs_are_purged(self):
        from .models import TorrentJob
        from .torrent_services import purge_expired_jobs

        job = self.create_job('old', status=TorrentJob.READY)
        directory = self.write_job_files(job, {'a.bin': b'x'})
        TorrentJob.objects.filter(pk=job.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(purge_expired_jobs(), 1)
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(directory.exists())

    def test_ready_torrent_media_streams_privately(self):
        from .models import TorrentJob

        job = self.create_job('movie', status=TorrentJob.READY)
        self.write_job_files(job, {'media/trailer.mp4': b'video-content'})

        player = self.client.get(reverse('polls:torrent_media_play', args=[job.pk]), {'path': 'media/trailer.mp4'})
        self.assertEqual(player.status_code, 200)
        self.assertContains(player, '<video')
        stream = self.client.get(
            reverse('polls:torrent_media_stream', args=[job.pk]),
            {'path': 'media/trailer.mp4'},
            HTTP_RANGE='bytes=0-4',
        )
        self.assertEqual(stream.status_code, 206)
        self.assertEqual(b''.join(stream.streaming_content), b'video')

        self.client.force_login(self.customer2)
        self.assertEqual(self.client.get(
            reverse('polls:torrent_media_stream', args=[job.pk]),
            {'path': 'media/trailer.mp4'},
        ).status_code, 404)

    def test_ready_torrent_with_cyrillic_names_lists_and_downloads(self):
        from .models import TorrentJob

        job = self.create_job('film', status=TorrentJob.READY)
        folder = 'Двенадцать свиданий до Рождества_2026_WEB-DLRip'
        self.write_job_files(job, {
            f'{folder}/{folder}.avi': b'avi-bytes',
            f'{folder}/{folder}.srt': b'subs',
        })

        self.assertEqual(self.client.get(reverse('polls:torrent')).status_code, 200)
        status = self.client.get(reverse('polls:torrent_status'))
        self.assertEqual(status.status_code, 200)
        files = status.json()['jobs'][0]['files']
        self.assertEqual(sorted(f['name'] for f in files), [f'{folder}.avi', f'{folder}.srt'])

        response = self.client.get(reverse('polls:torrent_file', args=[job.pk]), {'path': f'{folder}/{folder}.srt'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'subs')
        player = self.client.get(reverse('polls:torrent_media_play', args=[job.pk]), {'path': f'{folder}/{folder}.avi'})
        self.assertEqual(player.status_code, 200)


class TorrentDiskSpaceTests(TorrentQueueTests):
    GIB = 1024 ** 3

    def test_low_space_message_only_when_remaining_download_does_not_fit(self):
        from unittest import mock

        from . import torrent_services

        with mock.patch.object(torrent_services, 'free_disk_bytes', return_value=2 * self.GIB):
            self.assertEqual(torrent_services.low_space_message(1 * self.GIB), '')
            message = torrent_services.low_space_message(5 * self.GIB)
        self.assertIn('осталось мало места', message)
        self.assertIn('Освободите место и снимите закачку с паузы', message)
        self.assertIn('5.00 ГБ', message)

    def test_free_space_respects_hosting_quota(self):
        from pathlib import Path
        from unittest import mock

        from . import torrent_services

        home = Path(self.tempdir) / 'home'
        home.mkdir()
        (home / 'site.bin').write_bytes(b'x' * 1_000_000)
        with mock.patch.object(torrent_services, 'DISK_QUOTA_BYTES', 3_000_000), \
                mock.patch.object(torrent_services, 'DISK_USAGE_ROOT', str(home)):
            free = torrent_services.free_disk_bytes(max_age=0)
        self.assertLessEqual(free, 2_000_000)
        self.assertGreater(free, 1_900_000)

    def test_worker_pauses_job_with_warning_and_resume_clears_it(self):
        from unittest import mock

        from . import torrent_worker
        from .models import TorrentJob

        job = self.create_job('big', status=TorrentJob.DOWNLOADING)
        TorrentJob.objects.filter(pk=job.pk).update(started_at=timezone.now())
        handle = mock.Mock()
        warning = 'На сервере осталось мало места'
        with mock.patch.object(torrent_worker, 'low_space_message', return_value=warning):
            self.assertTrue(torrent_worker._pause_if_low_space(handle, job.pk, self.GIB, max_age=0))
        handle.pause.assert_called_once()
        job.refresh_from_db()
        self.assertEqual(job.status, TorrentJob.PAUSED)
        self.assertEqual(job.error_message, warning)

        with mock.patch.object(torrent_worker, 'low_space_message', return_value=''):
            self.assertFalse(torrent_worker._pause_if_low_space(mock.Mock(), job.pk, self.GIB, max_age=0))

        self.client.post(reverse('polls:torrent_toggle', args=[job.pk]))
        job.refresh_from_db()
        self.assertEqual(job.status, TorrentJob.DOWNLOADING)
        self.assertEqual(job.error_message, '')


class TorrentDeviceApiTests(FileStoreTestCase):
    create_job = TorrentQueueTests.create_job

    def auth(self, username='casey', password='x'):
        import base64

        token = base64.b64encode(f'{username}:{password}'.encode()).decode()
        return {'HTTP_AUTHORIZATION': f'Basic {token}'}

    def ready_job(self, name='movie', user=None):
        from .models import TorrentJob
        from .torrent_services import job_directory

        job = self.create_job(name, user=user, status=TorrentJob.READY)
        TorrentJob.objects.filter(pk=job.pk).update(finished_at=timezone.now())
        job.refresh_from_db()
        directory = job_directory(job)
        (directory / 'sub').mkdir(parents=True)
        (directory / 'a.mkv').write_bytes(b'12345')
        (directory / 'sub' / 'b.srt').write_bytes(b'abc')
        return job

    def setUp(self):
        super().setUp()
        from django.core.cache import cache

        cache.clear()
        self.client.logout()

    def test_device_requires_valid_customer_credentials(self):
        self.assertEqual(self.client.get(reverse('polls:torrent_device_ping')).status_code, 401)
        self.assertEqual(self.client.get(reverse('polls:torrent_device_ping'), **self.auth(password='bad')).status_code, 401)
        self.assertEqual(self.client.get(reverse('polls:torrent_device_ping'), **self.auth('demo')).status_code, 403)
        ok = self.client.get(reverse('polls:torrent_device_ping'), **self.auth())
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['username'], 'casey')
        self.assertIsNotNone(self.customer.torrent_device.last_seen_at)

    def test_device_login_is_throttled(self):
        from . import torrent_device_views

        for _ in range(torrent_device_views.FAILED_LOGIN_LIMIT):
            self.client.get(reverse('polls:torrent_device_ping'), **self.auth(password='bad'))
        blocked = self.client.get(reverse('polls:torrent_device_ping'), **self.auth())
        self.assertEqual(blocked.status_code, 429)

    def test_device_lists_downloads_files_and_done_deletes_everything(self):
        from .models import StoredFile, TorrentJob
        from .torrent_services import job_directory, publish_to_fileshare

        job = self.ready_job()
        other = self.ready_job('foreign', user=self.customer2)
        publish_to_fileshare(job)
        self.assertEqual(StoredFile.objects.filter(owner=self.customer, namespace=StoredFile.NAMESPACE_FILESHARE).count(), 2)

        listing = self.client.get(reverse('polls:torrent_device_jobs'), **self.auth()).json()
        self.assertEqual([item['id'] for item in listing['jobs']], [job.pk])
        files = {item['path']: item for item in listing['jobs'][0]['files']}
        self.assertEqual(set(files), {'a.mkv', 'sub/b.srt'})

        response = self.client.get(files['sub/b.srt']['url'], **self.auth())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'abc')
        escape = self.client.get(
            reverse('polls:torrent_device_file', args=[job.pk]) + '?path=../../secret', **self.auth(),
        )
        self.assertEqual(escape.status_code, 404)
        foreign = self.client.get(
            reverse('polls:torrent_device_file', args=[other.pk]) + '?path=a.mkv', **self.auth(),
        )
        self.assertEqual(foreign.status_code, 404)

        progress = self.client.get(listing['jobs'][0]['progress_url'] + '?bytes=4', **self.auth())
        self.assertEqual(progress.json()['transfer_progress'], 50.0)
        job.refresh_from_db()
        self.assertEqual(job.status, TorrentJob.TRANSFERRING)

        directory = job_directory(job)
        self.assertEqual(self.client.get(reverse('polls:torrent_device_done', args=[other.pk]), **self.auth()).status_code, 404)
        done = self.client.get(listing['jobs'][0]['done_url'], **self.auth())
        self.assertEqual(done.status_code, 200)
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(directory.exists())
        self.assertEqual(StoredFile.objects.filter(owner=self.customer, namespace=StoredFile.NAMESPACE_FILESHARE).count(), 0)
        self.assertTrue(TorrentJob.objects.filter(pk=other.pk).exists())
        self.customer.torrent_device.refresh_from_db()
        self.assertEqual(self.customer.torrent_device.delivered_count, 1)
        self.assertEqual(self.customer.torrent_device.delivered_bytes, 8)

    def test_device_can_list_jobs_without_files_and_page_through_them(self):
        job = self.ready_job()
        light = self.client.get(reverse('polls:torrent_device_jobs') + '?files=0', **self.auth()).json()
        entry = light['jobs'][0]
        self.assertNotIn('files', entry)
        self.assertEqual(entry['file_count'], 2)
        self.assertEqual(entry['total_bytes'], 8)

        first = self.client.get(entry['files_url'] + '?offset=0&limit=1', **self.auth()).json()
        second = self.client.get(entry['files_url'] + '?offset=1&limit=1', **self.auth()).json()
        self.assertEqual(first['total'], 2)
        self.assertEqual(len(first['files']), 1)
        self.assertEqual(len(second['files']), 1)
        self.assertNotEqual(first['files'][0]['path'], second['files'][0]['path'])
        self.assertEqual(self.client.get(entry['files_url'] + '?offset=2', **self.auth()).json()['files'], [])
        self.assertEqual(self.client.get(entry['files_url'] + '?offset=x', **self.auth()).status_code, 400)

        full = self.client.get(reverse('polls:torrent_device_jobs'), **self.auth()).json()
        self.assertEqual(len(full['jobs'][0]['files']), 2)
        self.assertEqual(full['jobs'][0]['id'], job.pk)

    def test_active_device_holds_queue_until_finished_torrent_is_taken(self):
        from .models import TorrentDevice
        from .torrent_services import next_job

        finished = self.ready_job()
        queued = self.create_job('next')
        self.assertEqual(next_job().pk, queued.pk)
        TorrentDevice.objects.create(owner=self.customer, last_seen_at=timezone.now())
        self.assertIsNone(next_job())
        self.client.get(reverse('polls:torrent_device_done', args=[finished.pk]), **self.auth())
        self.assertEqual(next_job().pk, queued.pk)

    def test_done_locks_only_the_job_row(self):
        # PostgreSQL rejects FOR UPDATE over select_related() of the nullable delivery_file join.
        from unittest import mock

        from django.db.models.query import QuerySet

        job = self.ready_job()
        locked = []
        original = QuerySet.select_for_update

        def spy(queryset, *args, **kwargs):
            result = original(queryset, *args, **kwargs)
            locked.append(result)
            return result

        with mock.patch.object(QuerySet, 'select_for_update', spy):
            response = self.client.get(reverse('polls:torrent_device_done', args=[job.pk]), **self.auth())
        self.assertEqual(response.status_code, 200)
        job_queries = [qs for qs in locked if qs.model.__name__ == 'TorrentJob']
        self.assertTrue(job_queries)
        for queryset in job_queries:
            self.assertFalse(queryset.query.select_related)

    def test_two_file_torrent_full_cycle_with_ranged_downloads(self):
        from .models import TorrentJob

        job = self.ready_job()
        light = self.client.get(reverse('polls:torrent_device_jobs') + '?files=0', **self.auth()).json()['jobs'][0]
        page = self.client.get(light['files_url'] + '?offset=0&limit=50', **self.auth()).json()['files']
        received = 0
        for entry in page:
            body = b''
            position = 0
            while True:
                response = self.client.get(
                    entry['url'], HTTP_RANGE=f'bytes={position}-{position + 1}', **self.auth(),
                )
                self.assertIn(response.status_code, (200, 206))
                chunk = b''.join(response.streaming_content)
                body += chunk
                position += len(chunk)
                if position >= entry['size']:
                    break
            self.assertEqual(len(body), entry['size'])
            received += entry['size']
            progress = self.client.get(light['progress_url'] + f'?bytes={received}', **self.auth())
            self.assertEqual(progress.status_code, 200)
            relist = self.client.get(light['files_url'] + '?offset=0&limit=50', **self.auth())
            self.assertEqual(relist.status_code, 200)
        job.refresh_from_db()
        self.assertEqual(job.status, TorrentJob.TRANSFERRING)
        done = self.client.get(light['done_url'], **self.auth())
        self.assertEqual(done.status_code, 200)
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertEqual(self.client.get(light['done_url'], **self.auth()).status_code, 404)

    def test_unexpected_error_returns_json_with_the_reason(self):
        from unittest import mock

        with mock.patch('filestore.torrent_device_views.release_stale_transfers', side_effect=RuntimeError('boom')):
            with self.assertLogs('filestore.torrent_device_views', level='ERROR'):
                response = self.client.get(reverse('polls:torrent_device_jobs'), **self.auth())
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json()['error'], 'server_error')
        self.assertIn('RuntimeError: boom', response.json()['detail'])

    def test_site_shows_how_many_files_the_phone_has_received(self):
        from .torrent_views import _status_text
        from .torrent_services import job_files

        job = self.ready_job()
        files = [{'size': item['size']} for item in job_files(job, limit=None)]
        first = files[0]['size']
        total = sum(item['size'] for item in files)
        self.client.get(
            reverse('polls:torrent_device_progress', args=[job.pk]) + f'?bytes={first}', **self.auth(),
        )
        job.refresh_from_db()
        text = _status_text(job, files)
        self.assertIn('файлов 1 из 2', text)
        self.assertNotIn('Подготовка', text)
        job.transfer_progress = 100.0 * first / total
        self.assertIn('файлов 1 из 2', _status_text(job, files))
