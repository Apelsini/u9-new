"""The single translator process.

It holds the translation model, answers live text requests from the web processes over a Unix
socket (so each Passenger process does not load ~400 MB of model), and translates queued
documents in between. Documents are translated in batches of 16 sentences, so a live text
request waits at most for one batch.
"""
import fcntl
import json
import os
import socketserver
import sys
import threading
import time
import traceback
from pathlib import Path

from django.db import close_old_connections
from django.utils import timezone

from . import services, translator_services
from .models import TranslationJob
from .translator_docs import DocumentError, count_characters, translate_document
from .translator_engine import Engine, EngineUnavailable, LANGUAGES

HEARTBEAT_INTERVAL_SECONDS = 10
HEARTBEAT_STALE_SECONDS = 60
IDLE_UNLOAD_SECONDS = 600
PURGE_INTERVAL_SECONDS = 600
PROGRESS_INTERVAL_SECONDS = 2
# Web page batches arrive as one JSON line: up to TRANSLATOR_SITE_MAX_CHARS characters of text.
MAX_REQUEST_BYTES = 1024 * 1024

_engine = None
_engine_lock = threading.Lock()


def shared_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = Engine(threads=os.environ.get('TRANSLATOR_THREADS', '1'))
        return _engine


def heartbeat_path():
    return services.storage_root() / '.translator_worker.heartbeat'


def worker_alive(now=None):
    try:
        age = (now or time.time()) - heartbeat_path().stat().st_mtime
    except OSError:
        return False
    return age <= HEARTBEAT_STALE_SECONDS


class Log:
    def __init__(self, stream=None):
        self.stream = stream or sys.stdout

    def __call__(self, message):
        self.stream.write(f'{timezone.localtime():%Y-%m-%d %H:%M:%S} {message}\n')
        self.stream.flush()


class Heartbeat(threading.Thread):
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


def _page_texts(texts):
    """Validate a batch of web page texts against the same limits the web process applies."""
    if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
        raise ValueError('Bad request.')
    if len(texts) > translator_services.MAX_SITE_TEXTS:
        raise ValueError('The page has too many texts.')
    if sum(len(text) for text in texts) > translator_services.max_site_chars():
        raise ValueError('The page text is too long.')
    return texts


class TextRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(MAX_REQUEST_BYTES + 1)
        try:
            if len(line) > MAX_REQUEST_BYTES:
                raise ValueError('The text is too long.')
            request = json.loads(line.decode('utf-8'))
            target = request.get('target')
            if target not in LANGUAGES:
                raise ValueError('Unknown target language.')
            if 'texts' in request:
                answer = {'translations': self.server.engine.translate(_page_texts(request['texts']), target)}
            else:
                text = str(request.get('text', ''))[:translator_services.MAX_TEXT_CHARS]
                answer = {'translation': self.server.engine.translate([text], target)[0]}
        except EngineUnavailable as exc:
            answer = {'error': str(exc)}
        except (ValueError, UnicodeDecodeError) as exc:
            answer = {'error': str(exc) or 'Bad request.'}
        except Exception:  # noqa: BLE001 - a bad request must never stop the worker
            self.server.log('text request failed:\n' + traceback.format_exc())
            answer = {'error': 'The translator hit an unexpected error.'}
        self.wfile.write(json.dumps(answer, ensure_ascii=False).encode('utf-8') + b'\n')


class TextServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, engine, log):
        self.engine = engine
        self.log = log
        super().__init__(str(path), TextRequestHandler)


def start_text_server(engine, log):
    path = translator_services.socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    old_umask = os.umask(0o177)
    try:
        server = TextServer(path, engine, log)
    finally:
        os.umask(old_umask)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _acquire_lock():
    path = services.storage_root() / '.translator_worker.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, 'a')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def process_job(job, engine, log=lambda message: None):
    started = time.monotonic()
    state = {'saved': 0.0, 'checked': 0.0, 'cancelled': False}

    def progress(fraction):
        now = time.monotonic()
        if now - state['saved'] >= PROGRESS_INTERVAL_SECONDS or fraction >= 1:
            state['saved'] = now
            TranslationJob.objects.filter(pk=job.pk).update(progress=min(max(fraction, 0), 1) * 0.98)

    def should_stop():
        now = time.monotonic()
        if now - state['checked'] >= PROGRESS_INTERVAL_SECONDS:
            state['checked'] = now
            state['cancelled'] = not TranslationJob.objects.filter(pk=job.pk).exists()
        return state['cancelled']

    def translate(texts, progress_cb, stop_cb):
        return engine.translate(texts, job.target_lang, progress_cb, stop_cb)

    temp_dir = services.storage_root() / '.translator_tmp'
    temp_dir.mkdir(parents=True, exist_ok=True)
    source = job.source_file
    temp_path = temp_dir / f'{job.pk}-{int(time.time())}{Path(job.original_name).suffix.lower()}'
    try:
        if source is None:
            raise DocumentError('The uploaded file is no longer on the server.')
        source_path = services.stored_file_path(source)
        if not source_path.is_file():
            raise DocumentError('The uploaded file is no longer on the server.')
        chars = count_characters(source_path)
        if chars > translator_services.max_document_chars():
            raise DocumentError(
                f'The document has about {chars:,} characters; the limit is '
                f'{translator_services.max_document_chars():,}. Split it into smaller files.'
            )
        log(f'job {job.pk}: {job.original_name} -> {job.target_lang}, ~{chars} chars')
        segments = translate_document(source_path, temp_path, translate, progress, should_stop)
        result = translator_services.deliver_result(job, temp_path)
        updated = TranslationJob.objects.filter(pk=job.pk).update(
            status=TranslationJob.DONE, progress=1, result_file=result, segments=segments,
            finished_at=timezone.now(), error='',
        )
        if not updated:
            log(f'job {job.pk}: deleted while translating; the result stays in Fileshare')
        log(f'job {job.pk}: done, {segments} segments in {time.monotonic() - started:.1f}s')
    except InterruptedError:
        log(f'job {job.pk}: cancelled by the user')
    except (DocumentError, EngineUnavailable) as exc:
        TranslationJob.objects.filter(pk=job.pk).update(
            status=TranslationJob.FAILED, error=str(exc)[:500], finished_at=timezone.now(),
        )
        log(f'job {job.pk}: failed: {exc}')
    except Exception:  # noqa: BLE001 - one broken document must not stop the queue
        TranslationJob.objects.filter(pk=job.pk).update(
            status=TranslationJob.FAILED, finished_at=timezone.now(),
            error='The document could not be translated. It may be damaged or use an unusual structure.',
        )
        log(f'job {job.pk}: crashed:\n{traceback.format_exc()}')
    finally:
        temp_path.unlink(missing_ok=True)


def run_worker(poll_seconds=2.0, once=False, output=None):
    log = Log(output)
    lock = _acquire_lock()
    if lock is None:
        raise RuntimeError('Another translator worker is already running.')
    heartbeat = Heartbeat()
    heartbeat.start()
    engine = shared_engine()
    server = start_text_server(engine, log)
    log(f'translator worker started (pid {os.getpid()}, socket {translator_services.socket_path()})')
    requeued = translator_services.requeue_interrupted_jobs()
    if requeued:
        log(f'requeued {requeued} interrupted job(s)')
    last_purge = 0.0
    try:
        while True:
            close_old_connections()
            if time.monotonic() - last_purge > PURGE_INTERVAL_SECONDS:
                last_purge = time.monotonic()
                translator_services.purge_expired_jobs()
                services.purge_expired_files()
            job = translator_services.claim_next_job()
            if job is not None:
                process_job(job, engine, log)
                continue
            if once:
                break
            if engine.unload_if_idle(IDLE_UNLOAD_SECONDS):
                log('model unloaded after idle time')
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        log('translator worker stopped')
    finally:
        server.shutdown()
        server.server_close()
        translator_services.socket_path().unlink(missing_ok=True)
        heartbeat.stop()
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
