import fcntl
import logging
import time

from django.db import connection, transaction
from django.utils import timezone

from . import services
from .models import TorrentJob
from .torrent_services import (
    DISK_USAGE_CACHE_SECONDS,
    MAX_DOWNLOAD_BYTES,
    clear_failed_job,
    delete_torrent_job,
    finish_download,
    job_directory,
    low_space_message,
    next_job,
    normalize_file_names,
    prepare_all_ready_jobs,
    publish_to_fileshare,
    worker_lock_path,
)

logger = logging.getLogger(__name__)
POSTGRES_LOCK_ID = 917_440_281
IP_FILTER_BLOCKED = 1
UPLOAD_RATE_LIMIT = 64 * 1024
STATUS_LOG_INTERVAL_SECONDS = 30
DISK_CHECK_INTERVAL_SECONDS = 60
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


def _alert_mask(libtorrent):
    category = getattr(libtorrent, 'alert_category', None)
    if category is None:
        return None
    mask = 0
    for name in ('error', 'tracker', 'status'):
        mask |= int(getattr(category, name, 0))
    return mask or None


def _session(libtorrent):
    settings = {
        'enable_dht': True,
        'enable_lsd': False,
        'enable_upnp': False,
        'enable_natpmp': False,
        'listen_interfaces': '0.0.0.0:6881,[::]:6881',
        # libtorrent throttles protocol messages (handshakes, piece requests) with the
        # upload limit too, so a near-zero value stalls downloads entirely.
        'upload_rate_limit': UPLOAD_RATE_LIMIT,
    }
    alert_mask = _alert_mask(libtorrent)
    if alert_mask is not None:
        settings['alert_mask'] = alert_mask
    session = libtorrent.session(settings)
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
    if handle is None:
        return None
    try:
        if handle.is_valid():
            session.remove_torrent(handle)
    except Exception:
        logger.exception('Could not remove torrent handle')
    return None


def _log_session_alerts(session):
    try:
        alerts = session.pop_alerts()
    except Exception:
        return
    for alert in alerts:
        try:
            logger.info('libtorrent: %s', alert.message())
        except Exception:
            continue


def _log_status(job_pk, status):
    logger.info(
        'Torrent job %s: state=%s peers=%s seeds=%s down=%.1f KiB/s progress=%.2f%% tracker=%s',
        job_pk,
        status.state,
        status.num_peers,
        status.num_seeds,
        float(status.download_rate) / 1024,
        float(status.progress) * 100,
        getattr(status, 'current_tracker', '') or '-',
    )


def _wanted_bytes(status, torrent_info):
    """Size of the selected files; libtorrent reports total_wanted as 0 until the torrent is checked."""
    wanted = int(status.total_wanted or 0)
    return wanted if wanted > 0 else int(torrent_info.total_size())


def _pause_if_low_space(handle, job_pk, remaining_bytes, max_age):
    """Pause the job with a warning when the rest of the download does not fit on disk."""
    try:
        message = low_space_message(remaining_bytes, max_age=max_age)
    except OSError:
        logger.exception('Could not measure free disk space for torrent job %s', job_pk)
        return False
    if not message:
        return False
    handle.pause()
    TorrentJob.objects.filter(pk=job_pk).update(
        status=TorrentJob.PAUSED,
        download_rate=0,
        error_message=message,
        updated_at=timezone.now(),
    )
    logger.warning('Torrent job %s paused: %s', job_pk, message)
    return True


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
        total_wanted = _wanted_bytes(status, torrent_info)
        if total_wanted > MAX_DOWNLOAD_BYTES:
            raise ValueError('This torrent exceeds the 50 GB per-job storage limit.')
        TorrentJob.objects.filter(pk=job.pk).update(
            info_hash=str(torrent_info.info_hash()),
            total_bytes=total_wanted,
            status=TorrentJob.DOWNLOADING,
            updated_at=timezone.now(),
        )

        last_status_log = 0.0
        # Checked before the first byte is written, after every resume, and once a minute.
        last_disk_check = None
        while True:
            current = TorrentJob.objects.select_related('owner').filter(pk=job.pk).first()
            if current is None:
                handle = _remove_handle(session, handle)
                return
            if current.status == TorrentJob.DELETING or not current.owner.is_staff:
                handle = _remove_handle(session, handle)
                delete_torrent_job(current)
                return
            if current.status == TorrentJob.PAUSED:
                handle.pause()
                last_disk_check = None
            else:
                now = time.monotonic()
                if last_disk_check is None or now - last_disk_check >= DISK_CHECK_INTERVAL_SECONDS:
                    fresh = last_disk_check is None
                    last_disk_check = now
                    status = handle.status()
                    remaining = _wanted_bytes(status, torrent_info) - int(status.total_wanted_done)
                    max_age = 0 if fresh else DISK_USAGE_CACHE_SECONDS
                    if _pause_if_low_space(handle, current.pk, remaining, max_age=max_age):
                        time.sleep(poll_seconds)
                        continue
                handle.resume()
                if current.status != TorrentJob.DOWNLOADING:
                    TorrentJob.objects.filter(pk=current.pk).update(
                        status=TorrentJob.DOWNLOADING,
                        updated_at=timezone.now(),
                    )

            status = handle.status()
            _log_session_alerts(session)
            now = time.monotonic()
            if now - last_status_log >= STATUS_LOG_INTERVAL_SECONDS:
                _log_status(current.pk, status)
                last_status_log = now
            progress = max(0.0, min(100.0, float(status.progress) * 100))
            download_rate = 0 if current.status == TorrentJob.PAUSED else max(0, int(status.download_rate))
            TorrentJob.objects.filter(pk=current.pk).update(
                download_progress=progress,
                download_rate=download_rate,
                total_bytes=_wanted_bytes(status, torrent_info),
                updated_at=timezone.now(),
            )
            if progress >= 100:
                finished_at = timezone.now()
                TorrentJob.objects.filter(pk=current.pk).update(
                    finished_at=finished_at,
                    download_rate=0,
                    updated_at=finished_at,
                )
                handle = _remove_handle(session, handle)
                expires_at = finish_download(current, download_directory)
                try:
                    normalize_file_names(download_directory)
                    publish_to_fileshare(current)
                except (OSError, ValueError):
                    logger.exception('Could not rename or publish files of torrent job %s', current.pk)
                TorrentJob.objects.filter(pk=current.pk).update(
                    status=TorrentJob.READY,
                    expires_at=expires_at,
                    download_progress=100,
                    transfer_progress=0,
                    error_message='',
                    updated_at=timezone.now(),
                )
                handle = _remove_handle(session, handle)
                return
            time.sleep(poll_seconds)
    except Exception as exc:
        logger.exception('Torrent job %s failed', job.pk)
        handle = _remove_handle(session, handle)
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
        try:
            prepare_all_ready_jobs()
        except Exception:
            logger.exception('Could not prepare previously finished torrent jobs')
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
