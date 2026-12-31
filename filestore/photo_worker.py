"""Single background worker for Photo Restore jobs.

Only one job runs at a time on the whole server (CPU inference is heavy and the cPanel account
has a small process limit). Previews are always taken before full-size jobs.
"""
import fcntl
import gc
import logging
import time

from django.db import connection
from django.utils import timezone

from . import photo_engine, photo_services
from .services import storage_root

logger = logging.getLogger(__name__)
POSTGRES_LOCK_ID = 917_440_282
PROGRESS_INTERVAL_SECONDS = 1.0
PURGE_INTERVAL_SECONDS = 600


def _acquire_lock():
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)', [POSTGRES_LOCK_ID])
            return ('postgres', cursor.fetchone()[0])
    path = storage_root() / '.photo_worker.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return ('file', False)
    return (handle, True)


def _release_lock(lock):
    kind, acquired = lock
    if not acquired:
        return
    if kind == 'postgres':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [POSTGRES_LOCK_ID])
        return
    fcntl.flock(kind.fileno(), fcntl.LOCK_UN)
    kind.close()


def process_job(project, kind):
    claimed = photo_services.claim(project, kind)
    if claimed is None:
        return False
    request_number, options = claimed
    last_report = [0.0]

    def progress(fraction):
        now = time.monotonic()
        if now - last_report[0] >= PROGRESS_INTERVAL_SECONDS or fraction >= 1.0:
            last_report[0] = now
            photo_services.report_progress(project.pk, kind, request_number, fraction)

    try:
        source_kind = 'thumb' if kind == 'preview' else 'original'
        image = photo_engine.load_rgb(photo_services.file_path(project, source_kind))
        result, notes = photo_engine.run_pipeline(
            image, options, progress,
            max_output_pixels=photo_services.max_output_pixels() if kind == 'full' else None,
        )
        photo_services.finish(project, kind, request_number, result, notes)
    except FileNotFoundError:
        # The project was deleted while it was being processed.
        photo_services.fail(project, kind, request_number, 'The project files are no longer available.')
    except photo_engine.EngineUnavailable as exc:
        photo_services.fail(project, kind, request_number, str(exc))
    except MemoryError:
        photo_services.fail(project, kind, request_number, 'Not enough server memory for this image. Try a smaller upscale.')
    except Exception as exc:  # noqa: BLE001 - one broken image must not stop the worker
        logger.exception('Photo restore job %s/%s failed', project.pk, kind)
        photo_services.fail(project, kind, request_number, f'Processing failed: {exc}')
    finally:
        photo_engine.release_sessions()
        gc.collect()
    return True


def run_worker(poll_seconds=2.0, once=False, output=None):
    lock = _acquire_lock()
    if not lock[1]:
        raise RuntimeError('Another photo restore worker is already running.')
    try:
        recovered = photo_services.recover_interrupted()
        if output and recovered:
            output.write(f'Re-queued {recovered} interrupted job(s).')
        last_purge = 0.0
        while True:
            if time.monotonic() - last_purge >= PURGE_INTERVAL_SECONDS:
                last_purge = time.monotonic()
                photo_services.purge_expired_projects(timezone.now())
            project, kind = photo_services.next_job()
            if project is not None:
                if output:
                    output.write(f'Processing {kind} for project {project.pk}')
                process_job(project, kind)
                continue
            if once:
                return
            connection.close_if_unusable_or_obsolete()
            time.sleep(poll_seconds)
    finally:
        _release_lock(lock)
