import shutil
from datetime import timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from . import services
from .models import TorrentJob


TORRENT_SOURCE_NAMESPACE = 'torrent_source'
TORRENT_OUTPUT_NAMESPACE = 'torrent_delivery'
MAX_TORRENT_BYTES = 10 * 1024 * 1024
MAX_PENDING_PER_USER = 20
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024 * 1024
MAX_LISTED_FILES = 500
DELIVERY_TTL = timedelta(hours=48)


def job_directory(job):
    root = services.storage_root().resolve()
    directory = (root / 'torrent_downloads' / str(job.work_id)).resolve()
    if root not in directory.parents:
        raise ValueError('Torrent directory escapes the private storage root')
    return directory


def worker_lock_path():
    root = services.storage_root().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / '.torrent-worker.lock'


def next_job():
    """Select the oldest queued head item across users, respecting each local order."""
    candidates = TorrentJob.objects.filter(status=TorrentJob.QUEUED).select_related(
        'owner', 'source_file',
    ).order_by('owner_id', 'position', 'created_at')
    heads = {}
    for job in candidates:
        heads.setdefault(job.owner_id, job)
    return min(heads.values(), key=lambda job: (job.created_at, job.pk), default=None)


def _iter_job_files(directory):
    for source in sorted(directory.rglob('*')):
        if source.is_symlink() or not source.is_file():
            continue
        relative = source.relative_to(directory)
        # libtorrent keeps partial pieces of skipped files in hidden "*.parts" files.
        if any(part.startswith('.') for part in relative.parts) or source.name.endswith('.parts'):
            continue
        resolved = source.resolve()
        if directory not in resolved.parents:
            continue
        yield resolved, relative.as_posix()


def job_files(job, limit=MAX_LISTED_FILES):
    """List the downloaded files of a ready job, one entry per file, without archiving."""
    if job.status not in (TorrentJob.READY, TorrentJob.TRANSFERRING):
        return []
    try:
        directory = job_directory(job)
        if not directory.is_dir():
            return []
        files = []
        for resolved, relative in _iter_job_files(directory):
            files.append({'path': relative, 'name': resolved.name, 'size': resolved.stat().st_size})
            if len(files) >= limit:
                break
        return files
    except (OSError, ValueError):
        return []


def resolve_job_file(job, relative):
    """Return the absolute path of one downloaded file, refusing anything outside the job folder."""
    if not relative or len(relative) > 1024 or '\x00' in relative or relative.startswith(('/', '\\')):
        raise ValueError('Invalid file path')
    directory = job_directory(job)
    candidate = directory / relative
    if candidate.is_symlink():
        raise ValueError('Invalid file path')
    resolved = candidate.resolve()
    if directory not in resolved.parents or not resolved.is_file():
        raise ValueError('File not found')
    return resolved


def finish_download(job, download_directory):
    """Validate the finished download folder; files stay in place to be fetched one by one."""
    total_size = 0
    count = 0
    for resolved, _relative in _iter_job_files(download_directory.resolve()):
        total_size += resolved.stat().st_size
        count += 1
        if total_size > MAX_DOWNLOAD_BYTES:
            raise ValueError('This torrent exceeds the 50 GB per-job storage limit.')
    if not count:
        raise ValueError('The torrent completed without any files to transfer.')
    return timezone.now() + DELIVERY_TTL


def release_legacy_archive(job):
    """Drop the ZIP built by older versions once the raw files are available individually."""
    if not job.delivery_file_id or job.status not in (TorrentJob.READY, TorrentJob.TRANSFERRING):
        return job
    if not job_files(job, limit=1):
        return job
    delivery = job.delivery_file
    job.expires_at = job.expires_at or delivery.expires_at or timezone.now() + DELIVERY_TTL
    job.status = TorrentJob.READY
    job.transfer_progress = 0
    job.delivery_file = None
    job.save(update_fields=['expires_at', 'status', 'transfer_progress', 'delivery_file', 'updated_at'])
    services.delete_stored_file(delivery)
    return job


def purge_expired_jobs(now=None):
    now = now or timezone.now()
    removed = 0
    for job in TorrentJob.objects.filter(
        status=TorrentJob.READY, expires_at__isnull=False, expires_at__lte=now,
    ).select_related('source_file', 'delivery_file'):
        delete_torrent_job(job)
        removed += 1
    return removed


def delete_torrent_job(job):
    """Remove the queue record, source .torrent, shared archive, and downloaded data."""
    source_file = job.source_file if job.source_file_id else None
    delivery_file = job.delivery_file if job.delivery_file_id else None
    directory = job_directory(job)
    job.delete()
    if delivery_file is not None:
        services.delete_stored_file(delivery_file)
    if source_file is not None:
        services.delete_stored_file(source_file)
    shutil.rmtree(directory, ignore_errors=True)


def clear_failed_job(job, error):
    TorrentJob.objects.filter(
        pk=job.pk,
        status__in=[TorrentJob.QUEUED, TorrentJob.PAUSED, TorrentJob.DOWNLOADING],
    ).update(
        status=TorrentJob.FAILED,
        error_message=str(error)[:500],
        updated_at=timezone.now(),
    )


def queue_position_for(user):
    return (TorrentJob.objects.filter(
        owner=user,
        status__in=[TorrentJob.QUEUED, TorrentJob.PAUSED],
    ).aggregate(max_position=Max('position'))['max_position'] or 0) + 1


def reorder_queue(user, job, direction):
    with transaction.atomic():
        queue = list(TorrentJob.objects.select_for_update().filter(
            owner=user,
            status__in=[TorrentJob.QUEUED, TorrentJob.PAUSED],
        ).order_by('position', 'created_at', 'pk'))
        index = next((i for i, item in enumerate(queue) if item.pk == job.pk), None)
        if index is None:
            return False
        target = index - 1 if direction == 'up' else index + 1
        if target < 0 or target >= len(queue):
            return False
        queue[index], queue[target] = queue[target], queue[index]
        for position, item in enumerate(queue, start=1):
            item.position = position
        TorrentJob.objects.bulk_update(queue, ['position'])
    return True
