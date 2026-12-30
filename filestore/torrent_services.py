import shutil
import zipfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.text import get_valid_filename

from . import services
from .models import StoredFile, TorrentJob


TORRENT_SOURCE_NAMESPACE = 'torrent_source'
TORRENT_OUTPUT_NAMESPACE = 'torrent_delivery'
MAX_TORRENT_BYTES = 10 * 1024 * 1024
MAX_PENDING_PER_USER = 20
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024 * 1024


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


def make_delivery_archive(job, download_directory):
    root = services.storage_root().resolve()
    archive_path = root / f'{job.work_id}.zip'
    total_size = 0
    files = []
    for source in download_directory.rglob('*'):
        if source.is_symlink() or not source.is_file():
            continue
        resolved = source.resolve()
        if download_directory.resolve() not in resolved.parents:
            continue
        total_size += resolved.stat().st_size
        if total_size > MAX_DOWNLOAD_BYTES:
            raise ValueError('This torrent exceeds the 50 GB per-job storage limit.')
        files.append((resolved, resolved.relative_to(download_directory.resolve()).as_posix()))
    if not files:
        raise ValueError('The torrent completed without any files to transfer.')

    try:
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for source, relative_name in files:
                archive.write(source, arcname=relative_name)
        safe_name = get_valid_filename(job.name)[:100] or 'torrent-download'
        with archive_path.open('rb') as handle:
            stored = services.save_upload(
                job.owner,
                File(handle, name=f'{safe_name}.zip'),
                namespace=TORRENT_OUTPUT_NAMESPACE,
            )
        return stored
    finally:
        archive_path.unlink(missing_ok=True)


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
