"""Translator jobs, Fileshare delivery and the client for live text translation."""
import json
import socket
import uuid
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.text import get_valid_filename

from . import services
from .models import StoredFile, TranslationJob
from .translator_docs import CONTENT_TYPES, FORMATS, LEGACY_FORMATS
from .translator_engine import LANGUAGES, detect_language, other_language

SOURCE_NAMESPACE = 'translator_source'
LANGUAGE_TAGS = {'en': 'EN', 'ru': 'RU'}
MAX_TEXT_CHARS = 5000
SOCKET_TIMEOUT_SECONDS = 30
SITE_SOCKET_TIMEOUT_SECONDS = 120
MAX_SITE_TEXTS = 10_000


class TranslatorUnavailable(RuntimeError):
    pass


def max_site_chars():
    """Characters of one web page that are translated; the rest of the page stays as it is."""
    return getattr(settings, 'TRANSLATOR_SITE_MAX_CHARS', 20_000)


def max_upload_bytes():
    return getattr(settings, 'TRANSLATOR_MAX_UPLOAD_MB', 20) * 1024 * 1024


def max_document_chars():
    return getattr(settings, 'TRANSLATOR_MAX_CHARS', 400_000)


def max_active_jobs():
    return getattr(settings, 'TRANSLATOR_MAX_ACTIVE_JOBS', 3)


def socket_path():
    return services.storage_root() / '.translator.sock'


def validate_upload(upload):
    """Return the lower-case extension of an acceptable document or raise ValueError."""
    name = upload.name or ''
    ext = Path(name).suffix.lower()
    if ext in LEGACY_FORMATS:
        raise ValueError(f'Old {ext} files are not supported. Save the file as {LEGACY_FORMATS[ext]} and upload it again.')
    if ext not in FORMATS:
        raise ValueError('Upload a Word (.docx), Excel (.xlsx), PowerPoint (.pptx) or PDF file.')
    if upload.size <= 0:
        raise ValueError('The file is empty.')
    if upload.size > max_upload_bytes():
        raise ValueError(f'The file is larger than {max_upload_bytes() // (1024 * 1024)} MB.')
    return ext


def active_job_count(user):
    return TranslationJob.objects.filter(owner=user, status__in=[TranslationJob.QUEUED, TranslationJob.RUNNING]).count()


def create_job(user, upload, target_lang):
    if target_lang not in LANGUAGES:
        raise ValueError('Choose English or Russian as the target language.')
    validate_upload(upload)
    if active_job_count(user) >= max_active_jobs():
        raise ValueError(f'You already have {max_active_jobs()} documents in the queue. Wait until one finishes.')
    stored = services.save_upload(user, upload, namespace=SOURCE_NAMESPACE)
    return TranslationJob.objects.create(
        owner=user,
        original_name=stored.original_name,
        target_lang=target_lang,
        source_file=stored,
        expires_at=stored.expires_at,
    )


def result_name(original_name, target_lang):
    path = Path(original_name)
    return f'{path.stem} ({LANGUAGE_TAGS[target_lang]}){path.suffix.lower()}'[:255]


def result_destination(job):
    """Disk path for the translated copy inside the owner's Fileshare folder."""
    name = result_name(job.original_name, job.target_lang)
    ascii_stem = Path(name).stem.encode('ascii', 'ignore').decode('ascii')
    try:
        stem = get_valid_filename(ascii_stem)[:80] if ascii_stem.strip(' .') else ''
    except Exception:  # noqa: BLE001 - get_valid_filename raises SuspiciousFileOperation for odd names
        stem = ''
    folder_name = services.user_folder_name(job.owner.username)
    folder = services.storage_root() / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    disk_name = f'{uuid.uuid4().hex[:12]}-{stem or "translation"}{Path(name).suffix}'
    return name, f'{folder_name}/{disk_name}', folder / disk_name


def deliver_result(job, translated_path):
    """Move the translated file into Fileshare with a short link and the usual 48-hour expiry."""
    name, stored_name, destination = result_destination(job)
    Path(translated_path).replace(destination)
    now = timezone.now()
    try:
        stored = StoredFile.objects.create(
            owner=job.owner,
            namespace=StoredFile.NAMESPACE_FILESHARE,
            original_name=name,
            stored_name=stored_name,
            size=destination.stat().st_size,
            content_type=CONTENT_TYPES[Path(name).suffix.lower()],
            created_at=now,
            auto_delete=True,
            expires_at=now + services.ttl(),
        )
        services.create_share_link(stored)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return stored


def claim_next_job():
    for job in TranslationJob.objects.filter(status=TranslationJob.QUEUED).order_by('created_at')[:5]:
        claimed = TranslationJob.objects.filter(pk=job.pk, status=TranslationJob.QUEUED).update(
            status=TranslationJob.RUNNING, started_at=timezone.now(), progress=0, error='',
        )
        if claimed:
            job.refresh_from_db()
            return job
    return None


def requeue_interrupted_jobs():
    """Jobs left running by a killed worker start again from the beginning."""
    return TranslationJob.objects.filter(status=TranslationJob.RUNNING).update(
        status=TranslationJob.QUEUED, progress=0, started_at=None,
    )


def delete_job(job):
    """Remove the job and its uploaded original; a finished translation stays in Fileshare."""
    source = job.source_file
    job.delete()
    if source is not None:
        services.delete_stored_file(source)


def purge_expired_jobs(now=None):
    now = now or timezone.now()
    removed = 0
    for job in TranslationJob.objects.filter(expires_at__lte=now).exclude(status=TranslationJob.RUNNING):
        delete_job(job)
        removed += 1
    return removed


def job_payload(job):
    result = job.result_file
    share = getattr(result, 'share_link', None) if result else None
    return {
        'id': job.pk,
        'name': job.original_name,
        'target': job.target_lang,
        'target_name': LANGUAGES[job.target_lang],
        'status': job.status,
        'status_label': job.get_status_display(),
        'progress': round(job.progress * 100, 1),
        'error': job.error,
        'created': timezone.localtime(job.created_at).strftime('%d.%m.%Y %H:%M'),
        'result_name': result.original_name if result else '',
        'result_size': result.size if result else 0,
        'short_path': reverse('polls:fileshare_download', args=[share.token]) if share else '',
        'expires': timezone.localtime(result.expires_at).strftime('%d.%m.%Y %H:%M') if result and result.expires_at else '',
        'auto_delete': bool(result and result.auto_delete),
    }


def resolve_target(text, requested):
    source = detect_language(text)
    if requested in LANGUAGES:
        return source, requested
    return source, other_language(source) if source else None


def translate_text(text, requested_target='auto'):
    """Translate a short text through the worker's socket (the models stay in one process)."""
    text = (text or '')[:MAX_TEXT_CHARS]
    source, target = resolve_target(text, requested_target)
    if not text.strip() or source is None or target is None:
        return {'translation': text, 'source': source, 'target': target}
    if getattr(settings, 'TRANSLATOR_INPROCESS', False):
        from .translator_worker import shared_engine

        translation = shared_engine().translate([text], target)[0]
        return {'translation': translation, 'source': source, 'target': target}
    answer = _ask_worker({'text': text, 'target': target}, SOCKET_TIMEOUT_SECONDS)
    return {'translation': answer.get('translation', ''), 'source': source, 'target': target}


def translate_texts(texts, target):
    """Translate many short texts (a web page) in one worker request; returns them in order."""
    if target not in LANGUAGES:
        raise ValueError('Unknown target language.')
    if not texts:
        return []
    if getattr(settings, 'TRANSLATOR_INPROCESS', False):
        from .translator_worker import shared_engine

        return shared_engine().translate(list(texts), target)
    answer = _ask_worker({'texts': list(texts), 'target': target}, SITE_SOCKET_TIMEOUT_SECONDS)
    translations = answer.get('translations')
    if not isinstance(translations, list) or len(translations) != len(texts):
        raise TranslatorUnavailable('The translator worker must be restarted to translate websites.')
    return translations


def _ask_worker(request, timeout):
    payload = json.dumps(request, ensure_ascii=False).encode('utf-8') + b'\n'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(socket_path()))
            client.sendall(payload)
            reply = client.makefile('rb').readline()
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        raise TranslatorUnavailable('The translator is starting on the server. Try again in a minute.') from exc
    except (socket.timeout, OSError) as exc:
        raise TranslatorUnavailable('The translator is busy. Try again in a moment.') from exc
    try:
        answer = json.loads(reply.decode('utf-8'))
    except ValueError as exc:
        raise TranslatorUnavailable('The translator returned an unreadable answer.') from exc
    if answer.get('error'):
        raise TranslatorUnavailable(answer['error'])
    return answer
