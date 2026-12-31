import importlib.util
import os
from pathlib import Path

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.utils.text import get_valid_filename
from django.views.decorators.http import require_GET, require_POST

from . import services
from .media_views import torrent_media_files
from .models import TorrentJob
from .torrent_services import (
    MAX_PENDING_PER_USER,
    MAX_TORRENT_BYTES,
    TORRENT_SOURCE_NAMESPACE,
    delete_torrent_job,
    queue_position_for,
    reorder_queue,
)


def is_customer(user):
    return bool(user.is_authenticated and user.is_staff)


def _locked(request):
    return render(request, 'filestore/torrent_locked.html', status=403)


def _jobs_for(user):
    return TorrentJob.objects.filter(owner=user).select_related(
        'delivery_file', 'source_file',
    ).order_by('position', 'created_at', 'pk')


def _status_text(job):
    if job.status == TorrentJob.QUEUED:
        return 'В очереди — загрузка еще не началась'
    if job.status == TorrentJob.PAUSED:
        return 'На паузе'
    if job.status == TorrentJob.DOWNLOADING:
        return f'Скачивается на сервере — {job.download_progress:.1f}%'
    if job.status == TorrentJob.READY:
        return 'Скачано на сервер — ожидает передачи на устройство'
    if job.status == TorrentJob.TRANSFERRING:
        return f'Передача на устройство — {job.transfer_progress:.1f}%'
    if job.status == TorrentJob.FAILED:
        return 'Ошибка загрузки'
    if job.status == TorrentJob.DELETING:
        return 'Удаляется'
    return job.get_status_display()


def _job_timing(job):
    timing = {
        'started_at': job.started_at.isoformat() if job.started_at else None,
        'finished_at': job.finished_at.isoformat() if job.finished_at else None,
        'download_rate': job.download_rate if job.status == TorrentJob.DOWNLOADING else 0,
        'eta_seconds': None,
        'duration_seconds': None,
        'average_rate': None,
    }
    if job.started_at and job.finished_at:
        duration = max(1.0, (job.finished_at - job.started_at).total_seconds())
        timing['duration_seconds'] = round(duration)
        timing['average_rate'] = job.total_bytes / duration if job.total_bytes else None
    elif job.status == TorrentJob.DOWNLOADING and job.download_rate > 0 and job.total_bytes:
        remaining = job.total_bytes * max(0.0, 100.0 - job.download_progress) / 100.0
        timing['eta_seconds'] = round(remaining / job.download_rate)
    return timing


def _job_json(job):
    can_control = job.status in (TorrentJob.QUEUED, TorrentJob.PAUSED, TorrentJob.DOWNLOADING)
    return {
        'id': job.pk,
        'timing': _job_timing(job),
        'media_files': torrent_media_files(job),
        'status': job.status,
        'status_text': _status_text(job),
        'download_progress': job.download_progress,
        'transfer_progress': job.transfer_progress,
        'total_bytes': job.total_bytes,
        'error_message': job.error_message,
        'can_pause': can_control and job.status != TorrentJob.PAUSED,
        'can_resume': job.status == TorrentJob.PAUSED,
        'can_move': job.status in (TorrentJob.QUEUED, TorrentJob.PAUSED),
        'can_retry': job.status == TorrentJob.FAILED,
        'can_download': job.status == TorrentJob.READY,
        'can_delete': job.status not in (TorrentJob.TRANSFERRING, TorrentJob.DELETING),
    }


@login_required(login_url=reverse_lazy('auth:login'))
def torrent_page(request):
    if not is_customer(request.user):
        return _locked(request)
    services.purge_expired_files()
    try:
        import libtorrent  # noqa: F401
        engine_ready = True
    except Exception:
        engine_ready = False

    jobs = list(_jobs_for(request.user))
    for job in jobs:
        job.status_text = _status_text(job)
        job.media_files = torrent_media_files(job)
    pending_count = sum(job.status in (
        TorrentJob.QUEUED, TorrentJob.PAUSED, TorrentJob.DOWNLOADING,
    ) for job in jobs)
    return render(request, 'filestore/torrent.html', {
        'jobs': jobs,
        'pending_count': pending_count,
        'max_pending': MAX_PENDING_PER_USER,
        'max_torrent_mb': MAX_TORRENT_BYTES // (1024 * 1024),
        'engine_ready': engine_ready,
        'status_url': reverse('polls:torrent_status'),
        'upload_url': reverse('polls:torrent_upload'),
        'queue_download_hours': 48,
    })


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_upload(request):
    if not is_customer(request.user):
        return _locked(request)
    torrent_file = request.FILES.get('torrent')
    if not torrent_file:
        messages.error(request, 'Выберите файл .torrent.')
        return redirect('polls:torrent')
    if not (torrent_file.name or '').lower().endswith('.torrent'):
        messages.error(request, 'Поддерживаются только файлы с расширением .torrent.')
        return redirect('polls:torrent')
    if torrent_file.size <= 0 or torrent_file.size > MAX_TORRENT_BYTES:
        messages.error(request, f'Размер .torrent должен быть от 1 байта до {MAX_TORRENT_BYTES // (1024 * 1024)} MB.')
        return redirect('polls:torrent')
    safe_upload_name = os.path.basename((torrent_file.name or 'download.torrent').replace('\\', '/'))
    display_name = Path(safe_upload_name).stem[:255] or 'torrent'
    source_file = None
    queue_full = False
    try:
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            pending = TorrentJob.objects.filter(
                owner=request.user,
                status__in=[TorrentJob.QUEUED, TorrentJob.PAUSED, TorrentJob.DOWNLOADING],
            ).count()
            if pending >= MAX_PENDING_PER_USER:
                queue_full = True
            else:
                source_file = services.save_upload(
                    request.user,
                    torrent_file,
                    namespace=TORRENT_SOURCE_NAMESPACE,
                )
                source_file.auto_delete = False
                source_file.expires_at = None
                source_file.save(update_fields=['auto_delete', 'expires_at'])
                TorrentJob.objects.create(
                    owner=request.user,
                    source_file=source_file,
                    name=display_name,
                    position=queue_position_for(request.user),
                )
    except (OSError, DatabaseError):
        if source_file is not None:
            services.delete_stored_file(source_file)
        messages.error(request, 'Не удалось сохранить .torrent на сервере.')
        return redirect('polls:torrent')
    if queue_full:
        messages.error(request, f'В вашей очереди уже максимум: {MAX_PENDING_PER_USER} торрентов.')
        return redirect('polls:torrent')
    messages.success(request, f'«{display_name}» добавлен в конец вашей очереди.')
    return redirect('polls:torrent')


@login_required(login_url=reverse_lazy('auth:login'))
@require_GET
def torrent_status(request):
    if not is_customer(request.user):
        return JsonResponse({'error': 'customers_only'}, status=403)
    return JsonResponse({'jobs': [_job_json(job) for job in _jobs_for(request.user)]})


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_toggle(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.user)
    if job.status == TorrentJob.PAUSED:
        job.status = TorrentJob.DOWNLOADING if job.started_at else TorrentJob.QUEUED
        messages.success(request, f'«{job.name}» продолжит загрузку по очереди.')
    elif job.status in (TorrentJob.QUEUED, TorrentJob.DOWNLOADING):
        job.status = TorrentJob.PAUSED
        messages.success(request, f'«{job.name}» поставлен на паузу.')
    else:
        messages.error(request, 'Для этого задания пауза сейчас недоступна.')
        return redirect('polls:torrent')
    job.save(update_fields=['status', 'updated_at'])
    return redirect('polls:torrent')


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_move(request, pk, direction):
    if not is_customer(request.user):
        return _locked(request)
    if direction not in ('up', 'down'):
        return redirect('polls:torrent')
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.user)
    reorder_queue(request.user, job, direction)
    return redirect('polls:torrent')


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_retry(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.user, status=TorrentJob.FAILED)
    job.status = TorrentJob.QUEUED
    job.started_at = None
    job.finished_at = None
    job.download_rate = 0
    job.error_message = ''
    job.position = queue_position_for(request.user)
    job.save(update_fields=[
        'status', 'started_at', 'finished_at', 'download_rate', 'error_message', 'position', 'updated_at',
    ])
    messages.success(request, f'«{job.name}» возвращен в конец очереди.')
    return redirect('polls:torrent')


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_delete(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.user)
    if job.status == TorrentJob.TRANSFERRING:
        messages.error(request, 'Дождитесь завершения передачи, прежде чем удалять этот торрент.')
    elif job.status == TorrentJob.DOWNLOADING or (job.status == TorrentJob.PAUSED and job.started_at):
        job.status = TorrentJob.DELETING
        job.save(update_fields=['status', 'updated_at'])
        messages.success(request, f'«{job.name}» удалится после остановки загрузчика.')
    else:
        name = job.name
        delete_torrent_job(job)
        messages.success(request, f'«{name}» и связанные файлы удалены.')
    return redirect('polls:torrent')


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_download(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    job = get_object_or_404(
        TorrentJob.objects.select_related('delivery_file'),
        pk=pk,
        owner=request.user,
    )
    if job.status not in (TorrentJob.READY, TorrentJob.TRANSFERRING) or not job.delivery_file_id:
        messages.error(request, 'Архив пока не готов для передачи.')
        return redirect('polls:torrent')
    stored = job.delivery_file
    if stored.is_expired():
        delete_torrent_job(job)
        messages.error(request, 'Срок хранения архива истек; задание и файлы удалены.')
        return redirect('polls:torrent')
    if job.status == TorrentJob.TRANSFERRING and (timezone.now() - job.updated_at).total_seconds() < 900:
        return JsonResponse({'error': 'transfer_in_progress'}, status=409)
    try:
        archive_path = services.stored_file_path(stored)
    except ValueError:
        return JsonResponse({'error': 'file_unavailable'}, status=404)
    if not archive_path.is_file():
        return JsonResponse({'error': 'file_unavailable'}, status=404)

    size = archive_path.stat().st_size
    TorrentJob.objects.filter(pk=job.pk, owner=request.user).update(
        status=TorrentJob.TRANSFERRING,
        transfer_progress=0,
        updated_at=timezone.now(),
    )

    def transfer_chunks():
        sent = 0
        last_update = 0
        completed = False
        try:
            with archive_path.open('rb') as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    sent += len(chunk)
                    yield chunk
                    if sent - last_update >= max(1, size // 50) or sent >= size:
                        last_update = sent
                        TorrentJob.objects.filter(pk=job.pk, status=TorrentJob.TRANSFERRING).update(
                            transfer_progress=min(100, sent * 100 / max(1, size)),
                            updated_at=timezone.now(),
                        )
            completed = sent == size
        finally:
            current = TorrentJob.objects.filter(pk=job.pk).first()
            if current is not None:
                if completed:
                    delete_torrent_job(current)
                else:
                    TorrentJob.objects.filter(pk=job.pk, status=TorrentJob.TRANSFERRING).update(
                        status=TorrentJob.READY,
                        transfer_progress=0,
                        updated_at=timezone.now(),
                    )

    response = StreamingHttpResponse(transfer_chunks(), content_type='application/zip')
    archive_name = get_valid_filename(job.name)[:100] or 'torrent-download'
    response['Content-Disposition'] = content_disposition_header(True, f'{archive_name}.zip')
    response['Content-Length'] = str(size)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
