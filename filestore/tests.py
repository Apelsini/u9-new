import io
import shutil
import tempfile
import zipfile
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

    def test_completed_transfer_cleans_queue_and_server_files(self):
        from .models import TorrentJob

        job = self.create_job('bundle', status=TorrentJob.READY)
        delivery = services.save_upload(
            self.customer,
            SimpleUploadedFile('bundle.zip', b'archive bytes'),
            namespace='torrent_delivery',
        )
        services.create_share_link(delivery)
        job.delivery_file = delivery
        job.save(update_fields=['delivery_file'])
        source_path = services.stored_file_path(job.source_file)
        delivery_path = services.stored_file_path(delivery)

        get_response = self.client.get(reverse('polls:torrent_download', args=[job.pk]))
        self.assertEqual(get_response.status_code, 405)
        response = self.client.post(reverse('polls:torrent_download', args=[job.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'archive bytes')
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(StoredFile.objects.filter(pk__in=[job.source_file_id, delivery.pk]).exists())
        self.assertFalse(source_path.exists())
        self.assertFalse(delivery_path.exists())


class TorrentMediaTests(FileStoreTestCase):
    def test_ready_torrent_media_streams_privately_and_remove_deletes_it(self):
        from .models import TorrentJob

        source = services.save_upload(
            self.customer,
            SimpleUploadedFile('movie.torrent', b'torrent metadata'),
            namespace='torrent_source',
        )
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('media/trailer.mp4', b'video-content')
        delivery = services.save_upload(
            self.customer,
            SimpleUploadedFile('movie.zip', archive_bytes.getvalue(), content_type='application/zip'),
            namespace='torrent_delivery',
        )
        job = TorrentJob.objects.create(
            owner=self.customer,
            source_file=source,
            delivery_file=delivery,
            name='movie',
            status=TorrentJob.READY,
        )

        player = self.client.get(reverse('polls:torrent_media_play', args=[job.pk]), {'member': 'media/trailer.mp4'})
        self.assertEqual(player.status_code, 200)
        self.assertContains(player, '<video')
        stream = self.client.get(
            reverse('polls:torrent_media_stream', args=[job.pk]),
            {'member': 'media/trailer.mp4'},
            HTTP_RANGE='bytes=0-4',
        )
        self.assertEqual(stream.status_code, 206)
        self.assertEqual(b''.join(stream.streaming_content), b'video')

        self.client.force_login(self.customer2)
        self.assertEqual(self.client.get(
            reverse('polls:torrent_media_stream', args=[job.pk]),
            {'member': 'media/trailer.mp4'},
        ).status_code, 404)
        self.client.force_login(self.customer)
        self.client.post(reverse('polls:torrent_delete', args=[job.pk]))
        self.assertFalse(TorrentJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(StoredFile.objects.filter(pk=delivery.pk).exists())
