"""Single background worker for Photo Restore jobs.

Only one job runs at a time on the whole server (CPU inference is heavy and the cPanel account
has a small process limit). Previews are always taken before full-size jobs.
"""
import fcntl
import gc
import os
import resource
import sys
import threading
import time
import traceback

from django.db import connection
from django.utils import timezone

from . import photo_engine, photo_services
from .services import storage_root

PROGRESS_INTERVAL_SECONDS = 1.0
PURGE_INTERVAL_SECONDS = 600
HEARTBEAT_INTERVAL_SECONDS = 10
HEARTBEAT_STALE_SECONDS = 60


def heartbeat_path():
    return storage_root() / '.photo_worker.heartbeat'


def worker_alive(now=None):
    """True when a worker process touched its heartbeat file recently."""
    try:
        age = (now or time.time()) - heartbeat_path().stat().st_mtime
    except OSError:
        return False
    return age <= HEARTBEAT_STALE_SECONDS


def peak_memory_mb():
    # ru_maxrss is in kilobytes on Linux.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


class Log:
    """Timestamped, immediately flushed log lines (stdout is a file under cron)."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout

    def __call__(self, message):
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        self.stream.write(f'{stamp} [pid {os.getpid()}] {message}\n')
        self.stream.flush()


class Heartbeat(threading.Thread):
    """Touches the heartbeat file while the worker lives, even during a long inference."""

    def __init__(self):
        super().__init__(daemon=True)
        self._stop = threading.Event()

    def run(self):
        path = heartbeat_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        while not self._stop.is_set():
            path.touch()
            self._stop.wait(HEARTBEAT_INTERVAL_SECONDS)

    def stop(self):
        self._stop.set()
        heartbeat_path().unlink(missing_ok=True)


def _acquire_lock():
    # A file lock, not a PostgreSQL advisory lock: the idle loop closes the DB connection,
    # which would silently release a session-level advisory lock.
    path = storage_root() / '.photo_worker.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _release_lock(handle):
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    handle.close()


def process_job(project, kind, log=lambda message: None):
    claimed = photo_services.claim(project, kind)
    if claimed is None:
        log(f'{kind} for project {project.pk} changed before it started; skipped')
        return False
    request_number, options = claimed
    last_report = [0.0]

    def progress(fraction):
        now = time.monotonic()
        if now - last_report[0] >= PROGRESS_INTERVAL_SECONDS or fraction >= 1.0:
            last_report[0] = now
            photo_services.report_progress(project.pk, kind, request_number, fraction)

    started = time.monotonic()
    log(f'Start {kind} for project {project.pk} (request {request_number}): {options}')
    try:
        source_kind = 'thumb' if kind == 'preview' else 'original'
        image = photo_engine.load_rgb(photo_services.file_path(project, source_kind))
        log(f'Loaded {source_kind} {image.size[0]}x{image.size[1]}')
        progress(0.01)
        result, notes = photo_engine.run_pipeline(
            image, options, progress,
            max_output_pixels=photo_services.max_output_pixels() if kind == 'full' else None,
            log=log,
        )
        photo_services.finish(project, kind, request_number, result, notes)
        log(f'Done {kind} for project {project.pk} in {time.monotonic() - started:.1f}s, '
            f'output {result.size[0]}x{result.size[1]}, peak memory {peak_memory_mb():.0f} MB')
    except FileNotFoundError:
        log(f'Project {project.pk} files disappeared; job dropped')
        photo_services.fail(project, kind, request_number, 'The project files are no longer available.')
    except photo_engine.EngineUnavailable as exc:
        log(f'Engine unavailable: {exc}')
        photo_services.fail(project, kind, request_number, str(exc))
    except MemoryError:
        log(f'MemoryError at peak {peak_memory_mb():.0f} MB')
        photo_services.fail(project, kind, request_number, 'Not enough server memory for this image. Try a smaller upscale.')
    except Exception as exc:  # noqa: BLE001 - one broken image must not stop the worker
        log(f'{kind} for project {project.pk} failed:\n{traceback.format_exc()}')
        photo_services.fail(project, kind, request_number, f'Processing failed: {exc}')
    finally:
        photo_engine.release_sessions()
        gc.collect()
    return True


def run_worker(poll_seconds=2.0, once=False, output=None):
    log = Log(output)
    lock = _acquire_lock()
    if lock is None:
        raise RuntimeError('Another photo restore worker is already running.')
    heartbeat = Heartbeat()
    heartbeat.start()
    try:
        status = photo_engine.engine_status()
        log(f'Worker started: python {sys.version.split()[0]}, onnxruntime '
            f'{photo_engine.runtime_version() or "NOT INSTALLED"}, threads {photo_engine.thread_count()}, '
            f'models {status["models"]}')
        recovered = photo_services.recover_interrupted()
        if recovered:
            log(f'Re-queued {recovered} job(s) left running by a previous worker '
                '(if this repeats, the host is killing the worker - see the exit line below each crash)')
        last_purge = 0.0
        while True:
            if time.monotonic() - last_purge >= PURGE_INTERVAL_SECONDS:
                last_purge = time.monotonic()
                photo_services.purge_expired_projects(timezone.now())
            project, kind = photo_services.next_job()
            if project is not None:
                process_job(project, kind, log)
                continue
            if once:
                return
            connection.close_if_unusable_or_obsolete()
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        log('Worker stopped')
    finally:
        heartbeat.stop()
        _release_lock(lock)
