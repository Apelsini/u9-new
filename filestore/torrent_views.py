import importlib.util
import os
from pathlib import Path

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.http import require_GET, require_POST

from . import services
from .media_views import torrent_file_entries
from django.utils import timezone

from .models import TorrentDevice, TorrentJob
from .torrent_services import (
    DELIVERY_TTL,
    DEVICE_ACTIVE_WINDOW,
    release_stale_transfers,
    MAX_PENDING_PER_USER,
    MAX_TORRENT_BYTES,
    TORRENT_SOURCE_NAMESPACE,
    delete_torrent_job,
    queue_position_for,
    release_legacy_archive,
    reorder_queue,
)


ANDROID_APK_URL = '/assets/u9-torrent-sync.apk'


def is_customer(user):
    return bool(user.is_authenticated and user.is_staff)


def _locked(request):
    return render(request, 'filestore/torrent_locked.html', status=403)


def _jobs_for(user):
    return TorrentJob.objects.filter(owner=user).select_related(
        'delivery_file', 'source_file',
    ).order_by('position', 'created_at', 'pk')


def _transfer_files(job, files):
    """How many files the phone has fully received, judging by the bytes it reported."""
    sizes = [item['size'] for item in files]
    total = sum(sizes)
    received = total * min(100.0, max(0.0, job.transfer_progress)) / 100.0
    done, running = 0, 0
    for size in sizes:
        running += size
        if running <= received + 1:
            done += 1
    return done, len(sizes)


def _status_text(job, files=()):
    if job.status == TorrentJob.TRANSFERRING and not job.delivery_file_id and files:
        done, count = _transfer_files(job, files)
        return f'Скачивается на телефон — файлов {done} из {count} ({job.transfer_progress:.0f}%)'
    if job.status == TorrentJob.QUEUED:
        return 'В очереди — загрузка еще не началась'
    if job.status == TorrentJob.PAUSED:
        return 'На паузе'
    if job.status == TorrentJob.DOWNLOADING:
        return f'Скачивается на сервере — {job.download_progress:.1f}%'
    if job.status == TorrentJob.READY:
        return 'Скачано на сервер — файлы можно скачать по одному'
    if job.status == TorrentJob.TRANSFERRING:
        if job.delivery_file_id:
            return 'Подготовка файлов'
        return f'Перекачивается на телефон — {job.transfer_progress:.0f}%'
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
    files = torrent_file_entries(job)
    return {
        'id': job.pk,
        'timing': _job_timing(job),
        'files': files,
        'expires_at': job.expires_at.isoformat() if job.expires_at else None,
        'status': job.status,
        'status_text': _status_text(job, files),
        'download_progress': job.download_progress,
        'transfer_progress': job.transfer_progress,
        'total_bytes': job.total_bytes,
        'error_message': job.error_message,
        'can_pause': can_control and job.status != TorrentJob.PAUSED,
        'can_resume': job.status == TorrentJob.PAUSED,
        'can_move': job.status in (TorrentJob.QUEUED, TorrentJob.PAUSED),
        'can_retry': job.status == TorrentJob.FAILED,
        'can_delete': job.status != TorrentJob.DELETING,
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

    release_stale_transfers()
    device = TorrentDevice.objects.filter(owner=request.user).first()
    device_active = bool(
        device and device.last_seen_at and device.last_seen_at >= timezone.now() - DEVICE_ACTIVE_WINDOW
    )
    jobs = [release_legacy_archive(job) for job in _jobs_for(request.user)]
    for job in jobs:
        job.files = torrent_file_entries(job)
        job.status_text = _status_text(job, job.files)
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
        'queue_download_hours': int(DELIVERY_TTL.total_seconds() // 3600),
        'device': device,
        'device_active': device_active,
        'android_apk_url': ANDROID_APK_URL,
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
    jobs = [release_legacy_archive(job) for job in _jobs_for(request.user)]
    return JsonResponse({'jobs': [_job_json(job) for job in jobs]})


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def torrent_toggle(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.user)
    if job.status == TorrentJob.PAUSED:
        job.status = TorrentJob.DOWNLOADING if job.started_at else TorrentJob.QUEUED
        job.error_message = ''
        messages.success(request, f'«{job.name}» продолжит загрузку по очереди.')
    elif job.status in (TorrentJob.QUEUED, TorrentJob.DOWNLOADING):
        job.status = TorrentJob.PAUSED
        messages.success(request, f'«{job.name}» поставлен на паузу.')
    else:
        messages.error(request, 'Для этого задания пауза сейчас недоступна.')
        return redirect('polls:torrent')
    job.save(update_fields=['status', 'error_message', 'updated_at'])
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
    if job.status == TorrentJob.DOWNLOADING or (job.status == TorrentJob.PAUSED and job.started_at):
        job.status = TorrentJob.DELETING
        job.save(update_fields=['status', 'updated_at'])
        messages.success(request, f'«{job.name}» удалится после остановки загрузчика.')
    else:
        name = job.name
        delete_torrent_job(job)
        messages.success(request, f'«{name}» и связанные файлы удалены.')
    return redirect('polls:torrent')
