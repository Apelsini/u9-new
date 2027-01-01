import json
import mimetypes
import os
import shutil
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from . import services
from .models import StoredFile, TorrentDevice, TorrentJob
from .translit import ascii_filename


TORRENT_SOURCE_NAMESPACE = 'torrent_source'
TORRENT_OUTPUT_NAMESPACE = 'torrent_delivery'
MAX_TORRENT_BYTES = 10 * 1024 * 1024
MAX_PENDING_PER_USER = 20
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024 * 1024
MAX_LISTED_FILES = 500
DELIVERY_TTL = timedelta(hours=48)
GIB = 1024 ** 3
# Space kept free for the site, logs, the database and other tools.
DISK_RESERVE_BYTES = getattr(settings, 'TORRENT_DISK_RESERVE_BYTES', 512 * 1024 * 1024)
# The hosting account limit (cPanel "Использование диска"). statvfs only sees the shared
# server disk, so account usage is measured separately. Set to 0 to rely on statvfs alone.
DISK_QUOTA_BYTES = getattr(settings, 'TORRENT_DISK_QUOTA_BYTES', 10 * 1000 ** 3)
DISK_USAGE_ROOT = getattr(settings, 'TORRENT_DISK_USAGE_ROOT', None)
DISK_USAGE_CACHE_SECONDS = 120
FILESHARE_MARKER = '.fileshare-published'
# The Android sync app polls every minute; after this long without a check-in it counts as offline
# and the queue no longer waits for it.
DEVICE_ACTIVE_WINDOW = timedelta(minutes=10)
LOW_SPACE_MESSAGE = (
    'На сервере осталось мало места (свободно {free}, для закачки нужно ещё {needed}), '
    'поэтому скачивание поставлено на паузу. Освободите место и снимите закачку с паузы для продолжения.'
)
_usage_cache = {}


def _format_gb(size):
    return f'{max(0, size) / GIB:.2f} ГБ'


def _allocated_bytes(root):
    """Allocated size of a tree (sparse-aware), like ``du``; unreadable entries are skipped."""
    total = 0
    linked = set()
    stack = [os.fsencode(str(root))]
    while stack:
        try:
            entries = os.scandir(stack.pop())
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        stat = entry.stat(follow_symlinks=False)
                        # Torrent files are hard-linked into Fileshare; count the data once.
                        if stat.st_nlink > 1:
                            key = (stat.st_dev, stat.st_ino)
                            if key in linked:
                                continue
                            linked.add(key)
                        total += getattr(stat, 'st_blocks', 0) * 512 or stat.st_size
                except OSError:
                    continue
    return total


def account_usage_bytes(root, max_age=DISK_USAGE_CACHE_SECONDS):
    cached = _usage_cache.get(str(root))
    now = time.monotonic()
    if cached and now - cached[0] < max_age:
        return cached[1]
    used = _allocated_bytes(root)
    _usage_cache[str(root)] = (now, used)
    return used


def free_disk_bytes(max_age=DISK_USAGE_CACHE_SECONDS):
    """Bytes still writable: the smaller of free disk space and what remains of the account quota."""
    storage = services.storage_root().resolve()
    storage.mkdir(parents=True, exist_ok=True)
    stats = os.statvfs(storage)
    free = stats.f_bavail * stats.f_frsize
    if DISK_QUOTA_BYTES:
        root = Path(DISK_USAGE_ROOT) if DISK_USAGE_ROOT else Path.home()
        free = min(free, DISK_QUOTA_BYTES - account_usage_bytes(root, max_age))
    return free


def low_space_message(remaining_bytes, max_age=DISK_USAGE_CACHE_SECONDS):
    """Return the pause warning when the rest of a download will not fit, else an empty string."""
    free = free_disk_bytes(max_age)
    needed = max(0, remaining_bytes) + DISK_RESERVE_BYTES
    if free >= needed:
        return ''
    return LOW_SPACE_MESSAGE.format(free=_format_gb(free - DISK_RESERVE_BYTES), needed=_format_gb(remaining_bytes))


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


def active_device_owner_ids(now=None):
    """Users whose Android sync app checked in recently."""
    now = now or timezone.now()
    return set(TorrentDevice.objects.filter(
        last_seen_at__gte=now - DEVICE_ACTIVE_WINDOW,
    ).values_list('owner_id', flat=True))


def device_held_owner_ids(now=None):
    """Users whose next torrent waits until the sync app has taken the finished one."""
    active = active_device_owner_ids(now)
    if not active:
        return set()
    return set(TorrentJob.objects.filter(
        owner_id__in=active,
        status__in=[TorrentJob.READY, TorrentJob.TRANSFERRING],
    ).values_list('owner_id', flat=True))


def next_job():
    """Select the oldest queued head item across users, respecting each local order."""
    candidates = TorrentJob.objects.filter(status=TorrentJob.QUEUED).exclude(
        owner_id__in=device_held_owner_ids(),
    ).select_related(
        'owner', 'source_file',
    ).order_by('owner_id', 'position', 'created_at')
    heads = {}
    for job in candidates:
        heads.setdefault(job.owner_id, job)
    return min(heads.values(), key=lambda job: (job.created_at, job.pk), default=None)


def display_name(text):
    """Filesystem name -> real Unicode.

    libtorrent writes UTF-8 names, but when the process runs without a UTF-8 locale (Passenger
    on cPanel) Python decodes them as surrogate escapes, which crash URL building and headers.
    Identity under a UTF-8 locale.
    """
    return os.fsencode(str(text)).decode('utf-8', 'replace')


def _filesystem_name(text):
    """Unicode name from a URL -> the string Python needs to open that UTF-8 file."""
    return os.fsdecode(text.encode('utf-8'))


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
            files.append({
                'path': display_name(relative),
                'name': display_name(resolved.name),
                'size': resolved.stat().st_size,
            })
            if limit is not None and len(files) >= limit:
                break
        return files
    except (OSError, ValueError):
        return []


def resolve_job_file(job, relative):
    """Return the absolute path of one downloaded file, refusing anything outside the job folder."""
    if not relative or len(relative) > 1024 or '\x00' in relative or relative.startswith(('/', '\\')):
        raise ValueError('Invalid file path')
    directory = job_directory(job)
    candidate = directory / _filesystem_name(relative)
    if candidate.is_symlink():
        raise ValueError('Invalid file path')
    resolved = candidate.resolve()
    if directory not in resolved.parents or not resolved.is_file():
        raise ValueError('File not found')
    return resolved


def _unique_name(parent, name):
    candidate = name
    stem, extension = os.path.splitext(name)
    counter = 2
    while os.path.lexists(os.path.join(parent, candidate)):
        candidate = stem + b'_' + str(counter).encode() + extension
        counter += 1
    return candidate


def normalize_file_names(directory):
    """Rename every file and folder under ``directory`` to ASCII (transliterated, ``_`` for spaces).

    Works on raw bytes so it succeeds even when Python runs with an ASCII filesystem encoding.
    """
    renamed = 0
    root = os.fsencode(str(directory))
    for parent, folders, files in os.walk(root, topdown=False):
        for name in files + folders:
            if name.startswith(b'.'):
                continue
            decoded = name.decode('utf-8', 'replace')
            target = ascii_filename(decoded).encode('ascii')
            if target == name:
                continue
            target = _unique_name(parent, target)
            os.rename(os.path.join(parent, name), os.path.join(parent, target))
            renamed += 1
    return renamed


def publish_to_fileshare(job):
    """Show the downloaded files in the owner's Fileshare folder with short links and 48h expiry.

    Files are hard-linked, so they take no extra disk space, and deleting one side keeps the other.
    """
    directory = job_directory(job)
    marker = directory / FILESHARE_MARKER
    if marker.exists() or not directory.is_dir():
        return 0
    folder_name = services.user_folder_name(job.owner.username)
    folder = services.storage_root() / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    published_ids = []
    for resolved, _relative in _iter_job_files(directory):
        name = ascii_filename(resolved.name)
        disk_name = f'{uuid.uuid4().hex[:12]}-{name}'
        destination = folder / disk_name
        size = resolved.stat().st_size
        try:
            os.link(resolved, destination)
        except OSError:
            if low_space_message(size, max_age=0):
                continue
            shutil.copyfile(resolved, destination)
        now = timezone.now()
        stored = StoredFile.objects.create(
            owner=job.owner,
            namespace=StoredFile.NAMESPACE_FILESHARE,
            original_name=name,
            stored_name=f'{folder_name}/{disk_name}',
            size=size,
            content_type=(mimetypes.guess_type(name)[0] or 'application/octet-stream')[:128],
            created_at=now,
            auto_delete=True,
            expires_at=now + services.ttl(),
        )
        services.create_share_link(stored)
        published_ids.append(stored.pk)
    marker.write_text(json.dumps({'count': len(published_ids), 'ids': published_ids}))
    return len(published_ids)


def _published_ids(directory):
    try:
        data = json.loads((directory / FILESHARE_MARKER).read_text())
    except (OSError, ValueError):
        return []
    # Markers written by older versions hold only the file count.
    if not isinstance(data, dict):
        return []
    return [pk for pk in data.get('ids', []) if isinstance(pk, int)]


def fileshare_copies(job):
    """Fileshare entries published from this job: recorded IDs plus hard links to the same data."""
    directory = job_directory(job)
    copies = {}
    ids = _published_ids(directory)
    owned = StoredFile.objects.filter(owner_id=job.owner_id, namespace=StoredFile.NAMESPACE_FILESHARE)
    for stored in owned.filter(pk__in=ids):
        copies[stored.pk] = stored
    inodes = set()
    if directory.is_dir():
        for resolved, _relative in _iter_job_files(directory):
            try:
                stat = resolved.stat()
            except OSError:
                continue
            inodes.add((stat.st_dev, stat.st_ino))
    if inodes:
        for stored in owned.exclude(pk__in=list(copies)):
            try:
                stat = services.stored_file_path(stored).stat()
            except (OSError, ValueError):
                continue
            if (stat.st_dev, stat.st_ino) in inodes:
                copies[stored.pk] = stored
    return list(copies.values())


def prepare_ready_files(job):
    """Rename to ASCII and publish to Fileshare; safe to repeat for jobs finished by older versions."""
    directory = job_directory(job)
    if not directory.is_dir() or (directory / FILESHARE_MARKER).exists():
        return 0
    normalize_file_names(directory)
    return publish_to_fileshare(job)


def prepare_all_ready_jobs():
    done = 0
    for job in TorrentJob.objects.filter(status=TorrentJob.READY).select_related('owner'):
        try:
            done += prepare_ready_files(job)
        except (OSError, ValueError):
            continue
    return done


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
        status__in=[TorrentJob.READY, TorrentJob.TRANSFERRING], expires_at__isnull=False, expires_at__lte=now,
    ).select_related('source_file', 'delivery_file'):
        delete_torrent_job(job)
        removed += 1
    return removed


def delete_torrent_job(job, remove_fileshare=False):
    """Remove the queue record, source .torrent, shared archive, and downloaded data.

    With ``remove_fileshare`` the Fileshare entries published from this torrent go too.
    """
    source_file = job.source_file if job.source_file_id else None
    delivery_file = job.delivery_file if job.delivery_file_id else None
    directory = job_directory(job)
    shared = fileshare_copies(job) if remove_fileshare else []
    job.delete()
    for stored in shared:
        services.delete_stored_file(stored)
    if delivery_file is not None:
        services.delete_stored_file(delivery_file)
    if source_file is not None:
        services.delete_stored_file(source_file)
    shutil.rmtree(directory, ignore_errors=True)


def release_stale_transfers(now=None):
    """Return jobs to "ready" when the device that was taking them went offline."""
    now = now or timezone.now()
    return TorrentJob.objects.filter(status=TorrentJob.TRANSFERRING, delivery_file__isnull=True).exclude(
        owner_id__in=active_device_owner_ids(now),
    ).update(status=TorrentJob.READY, transfer_progress=0, updated_at=now)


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
