import os

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.http import require_POST, require_http_methods

from . import services
from .media import media_details
from .models import ShareLink, StoredFile, TorrentJob


def is_customer(user):
    return bool(user.is_authenticated and user.is_staff)


def _locked(request):
    return render(request, 'filestore/fileshare_locked.html', status=403)


def _file_rows(user):
    files = (
        StoredFile.objects.filter(owner=user, namespace__in=[StoredFile.NAMESPACE_FILESHARE, 'torrent_delivery'])
        .select_related('share_link')
        .prefetch_related('share_link__downloads', 'torrent_delivery_jobs')
        .order_by('-created_at')
    )
    rows = []
    for stored in files:
        torrent_job = next(iter(stored.torrent_delivery_jobs.all()), None)
        if stored.namespace == 'torrent_delivery':
            share = None
            logs = []
        else:
            share = getattr(stored, 'share_link', None)
            if share is None:
                share = services.create_share_link(stored)
            logs = list(share.downloads.all())
        rows.append({
            'file': stored,
            'share': share,
            'torrent_job': torrent_job,
            'downloads': logs,
            'unique_ips': sorted({log.ip for log in logs if log.ip}),
            'short_path': reverse('polls:fileshare_download', args=[share.token]) if share else None,
            'media_path': reverse('polls:fileshare_play', args=[share.token]) if share and media_details(stored.original_name) else None,
        })
    return rows


@login_required(login_url=reverse_lazy('auth:login'))
def fileshare(request):
    if not is_customer(request.user):
        return _locked(request)

    services.purge_expired_files()

    if request.method == 'POST':
        uploads = request.FILES.getlist('files')
        if not uploads:
            messages.error(request, 'Choose a file first or drop one on the desk.')
            return redirect('polls:fileshare')

        max_mb = settings.FILESHARE_MAX_UPLOAD_BYTES // (1024 * 1024)
        stored_any = False
        for upload in uploads:
            display_name = os.path.basename(upload.name or 'file') or 'file'
            if upload.size <= 0:
                messages.error(request, f'"{display_name}" is empty and was skipped.')
                continue
            if upload.size > settings.FILESHARE_MAX_UPLOAD_BYTES:
                messages.error(request, f'"{display_name}" is larger than {max_mb} MB and was skipped.')
                continue
            try:
                stored = services.save_upload(request.user, upload)
                link = services.create_share_link(stored)
            except OSError:
                messages.error(request, f'Could not store "{display_name}" on the server.')
                continue
            stored_any = True
            messages.success(
                request,
                f'"{stored.original_name}" is on the desk — short link u9.by/3/{link.token}',
            )
        if not stored_any:
            return redirect('polls:fileshare')
        return redirect('polls:fileshare')

    rows = _file_rows(request.user)
    return render(request, 'filestore/fileshare.html', {
        'rows': rows,
        'folder_name': services.user_folder_name(request.user.username),
        'ttl_hours': settings.FILESHARE_TTL_HOURS,
        'max_upload_mb': settings.FILESHARE_MAX_UPLOAD_BYTES // (1024 * 1024),
        'total_size': sum(row['file'].size for row in rows),
    })


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def fileshare_toggle(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    stored = get_object_or_404(
        StoredFile, pk=pk, owner=request.user, namespace=StoredFile.NAMESPACE_FILESHARE,
    )
    services.set_auto_delete(stored, not stored.auto_delete)
    if stored.auto_delete:
        messages.success(
            request,
            f'Auto-deletion is on for "{stored.original_name}" — it will be removed in '
            f'{settings.FILESHARE_TTL_HOURS} hours.',
        )
    else:
        messages.success(
            request,
            f'Auto-deletion is off for "{stored.original_name}" — it stays until you delete it.',
        )
    return redirect(f"{reverse('polls:fileshare')}#file-{stored.pk}")


@login_required(login_url=reverse_lazy('auth:login'))
@require_POST
def fileshare_delete(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    stored = get_object_or_404(
        StoredFile, pk=pk, owner=request.user,
        namespace__in=[StoredFile.NAMESPACE_FILESHARE, 'torrent_delivery'],
    )
    job = TorrentJob.objects.filter(delivery_file=stored).first()
    if job is not None and job.status == TorrentJob.TRANSFERRING:
        messages.error(request, 'Wait for the active torrent transfer to finish before deleting this archive.')
        return redirect('polls:fileshare')
    name = stored.original_name
    if job is not None:
        from .torrent_services import delete_torrent_job

        delete_torrent_job(job)
    else:
        services.delete_stored_file(stored)
    messages.success(request, f'"{name}" was deleted and its short link stopped working.')
    return redirect('polls:fileshare')


@require_http_methods(['GET', 'HEAD'])
def fileshare_download(request, token):
    link = ShareLink.objects.select_related('stored_file').filter(token=token).first()
    if link is None:
        return render(request, 'filestore/fileshare_gone.html', {'reason': 'missing'}, status=404)

    stored = link.stored_file
    if stored.namespace == 'torrent_delivery':
        if not (
            request.user.is_authenticated
            and is_customer(request.user)
            and stored.owner_id == request.user.pk
        ):
            raise Http404('File not found')
        return redirect('polls:torrent')
    if stored.is_expired():
        services.delete_stored_file(stored)
        return render(request, 'filestore/fileshare_gone.html', {'reason': 'expired'}, status=410)

    try:
        path = services.stored_file_path(stored)
    except ValueError:
        raise Http404('File not found')
    if not path.is_file():
        return render(request, 'filestore/fileshare_gone.html', {'reason': 'missing'}, status=404)

    if request.method == 'GET':
        services.record_download(
            link,
            ip=services.client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )

    response = FileResponse(
        open(path, 'rb'),
        as_attachment=True,
        filename=stored.original_name,
        content_type='application/octet-stream',
    )
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response
