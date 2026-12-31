import fcntl
import logging
import time

from django.db import connection, transaction
from django.utils import timezone

from . import services
from .models import TorrentJob
from .torrent_services import (
    MAX_DOWNLOAD_BYTES,
    clear_failed_job,
    delete_torrent_job,
    job_directory,
    make_delivery_archive,
    next_job,
    worker_lock_path,
)

logger = logging.getLogger(__name__)
POSTGRES_LOCK_ID = 917_440_281
IP_FILTER_BLOCKED = 1
PRIVATE_IP_RANGES = [
    ('0.0.0.0', '0.255.255.255'),
    ('10.0.0.0', '10.255.255.255'),
    ('100.64.0.0', '100.127.255.255'),
    ('127.0.0.0', '127.255.255.255'),
    ('169.254.0.0', '169.254.255.255'),
    ('172.16.0.0', '172.31.255.255'),
    ('192.0.0.0', '192.0.0.255'),
    ('192.168.0.0', '192.168.255.255'),
    ('224.0.0.0', '255.255.255.255'),
    ('::', '::1'),
    ('fc00::', 'fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),
    ('fe80::', 'febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),
    ('ff00::', 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),
]


def _acquire_global_lock():
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)', [POSTGRES_LOCK_ID])
            acquired = cursor.fetchone()[0]
        return ('postgres', acquired)

    lock_file = worker_lock_path().open('a+')
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return ('file', False)
    return (lock_file, True)


def _release_global_lock(lock):
    kind, acquired = lock
    if not acquired:
        return
    if kind == 'postgres':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [POSTGRES_LOCK_ID])
        return
    fcntl.flock(kind.fileno(), fcntl.LOCK_UN)
    kind.close()


def _session(libtorrent):
    session = libtorrent.session({
        'enable_dht': True,
        'enable_lsd': False,
        'enable_upnp': False,
        'enable_natpmp': False,
        'listen_interfaces': '0.0.0.0:6881,[::]:6881',
        'upload_rate_limit': 1,
    })
    ip_filter = libtorrent.ip_filter()
    for first, last in PRIVATE_IP_RANGES:
        # The Python binding takes address strings and exposes no named constant for the
        # "blocked" flag; libtorrent defines ip_filter::blocked as 1.
        ip_filter.add_rule(first, last, IP_FILTER_BLOCKED)
    session.set_ip_filter(ip_filter)
    return session


def _active_job():
    return TorrentJob.objects.filter(
        status__in=[TorrentJob.DOWNLOADING, TorrentJob.DELETING, TorrentJob.PAUSED],
        started_at__isnull=False,
    ).select_related('source_file', 'owner').order_by('started_at', 'pk').first()


def _claim_next_job():
    with transaction.atomic():
        job = next_job()
        if job is None:
            return None
        job.status = TorrentJob.DOWNLOADING
        job.started_at = job.started_at or timezone.now()
        job.error_message = ''
        job.save(update_fields=['status', 'started_at', 'error_message', 'updated_at'])
        return job


def _remove_handle(session, handle):
    if handle is not None:
        try:
            session.remove_torrent(handle)
        except Exception:
            logger.exception('Could not remove torrent handle')


def _process_job(session, libtorrent, job, poll_seconds):
    handle = None
    try:
        if job.status == TorrentJob.DELETING or not job.owner.is_staff:
            delete_torrent_job(job)
            return

        source_path = services.stored_file_path(job.source_file)
        download_directory = job_directory(job)
        download_directory.mkdir(parents=True, exist_ok=True)
        download_directory.chmod(0o700)
        torrent_info = libtorrent.torrent_info(str(source_path))
        handle = session.add_torrent({
            'ti': torrent_info,
            'save_path': str(download_directory),
            'storage_mode': libtorrent.storage_mode_t.storage_mode_sparse,
        })
        status = handle.status()
        total_wanted = int(status.total_wanted)
        if total_wanted > MAX_DOWNLOAD_BYTES:
            raise ValueError('This torrent exceeds the 50 GB per-job storage limit.')
        TorrentJob.objects.filter(pk=job.pk).update(
            info_hash=str(torrent_info.info_hash()),
            total_bytes=total_wanted,
            status=TorrentJob.DOWNLOADING,
            updated_at=timezone.now(),
        )

        while True:
            current = TorrentJob.objects.select_related('owner').filter(pk=job.pk).first()
            if current is None:
                _remove_handle(session, handle)
                return
            if current.status == TorrentJob.DELETING or not current.owner.is_staff:
                _remove_handle(session, handle)
                delete_torrent_job(current)
                return
            if current.status == TorrentJob.PAUSED:
                handle.pause()
            else:
                handle.resume()
                if current.status != TorrentJob.DOWNLOADING:
                    TorrentJob.objects.filter(pk=current.pk).update(
                        status=TorrentJob.DOWNLOADING,
                        updated_at=timezone.now(),
                    )

            status = handle.status()
            progress = max(0.0, min(100.0, float(status.progress) * 100))
            TorrentJob.objects.filter(pk=current.pk).update(
                download_progress=progress,
                total_bytes=int(status.total_wanted),
                updated_at=timezone.now(),
            )
            if progress >= 100:
                delivery_file = make_delivery_archive(current, download_directory)
                TorrentJob.objects.filter(pk=current.pk).update(
                    status=TorrentJob.READY,
                    delivery_file=delivery_file,
                    download_progress=100,
                    transfer_progress=0,
                    error_message='',
                    updated_at=timezone.now(),
                )
                _remove_handle(session, handle)
                handle = None
                return
            time.sleep(poll_seconds)
    except Exception as exc:
        logger.exception('Torrent job %s failed', job.pk)
        clear_failed_job(job, exc)
    finally:
        _remove_handle(session, handle)


def run_worker(poll_seconds=2, once=False, output=None):
    try:
        import libtorrent
    except ImportError as exc:
        raise RuntimeError(
            'libtorrent Python bindings are missing. Install a build matching the cPanel Python '
            'version before starting the torrent worker.'
        ) from exc

    lock = _acquire_global_lock()
    if not lock[1]:
        if output:
            output.write('Another torrent worker already owns the global lock.\n')
        return False

    try:
        session = _session(libtorrent)
        while True:
            job = _active_job()
            if job is None:
                job = _claim_next_job()
            if job is None:
                if once:
                    return True
                time.sleep(poll_seconds)
                continue
            _process_job(session, libtorrent, job, poll_seconds)
            if once:
                return True
    finally:
        _release_global_lock(lock)
