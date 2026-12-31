import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import photo_engine, photo_services
from .models import PhotoProject
from .photo_worker import worker_alive
from .torrent_views import is_customer

STATUS_TEXT = {
    PhotoProject.IDLE: 'Not started',
    PhotoProject.QUEUED: 'Queued on the server',
    PhotoProject.RUNNING: 'Processing',
    PhotoProject.DONE: 'Ready',
    PhotoProject.FAILED: 'Failed',
}


def _locked(request):
    return render(request, 'filestore/photo_restore_locked.html', status=403)


def _owned(request, pk):
    return get_object_or_404(PhotoProject.objects.select_related('owner'), pk=pk, owner=request.user)


WORKER_DOWN_TEXT = 'Waiting for the server worker (it is not running, the job will start when it does)'


def _job_json(project, kind, worker_up=True):
    status = getattr(project, f'{kind}_status')
    busy = status in (PhotoProject.QUEUED, PhotoProject.RUNNING)
    return {
        'status': status,
        'status_text': STATUS_TEXT[status] if worker_up or not busy else WORKER_DOWN_TEXT,
        'worker_alive': worker_up,
        'progress': getattr(project, f'{kind}_progress'),
        'error': getattr(project, f'{kind}_error'),
        'notes': getattr(project, f'{kind}_notes'),
        'settings': getattr(project, f'{kind}_settings') or None,
        'busy': busy,
    }


def project_json(project):
    files = photo_services.file_entries(project)
    worker_up = worker_alive()
    for entry in files:
        base = reverse('polls:restore_file', args=[project.pk, entry['kind']])
        entry['url'] = f'{base}?v={entry["version"]}'
        entry['download_url'] = f'{base}?download=1'
    return {
        'id': project.pk,
        'name': project.original_name,
        'width': project.width,
        'height': project.height,
        'full_width': project.full_width,
        'full_height': project.full_height,
        'created_at': project.created_at.isoformat(),
        'expires_at': project.expires_at.isoformat(),
        'preview': _job_json(project, 'preview', worker_up),
        'full': _job_json(project, 'full', worker_up),
        'files': files,
        'status_url': reverse('polls:restore_status', args=[project.pk]),
        'preview_url': reverse('polls:restore_run', args=[project.pk, 'preview']),
        'process_url': reverse('polls:restore_run', args=[project.pk, 'full']),
    }


@login_required
@require_GET
def restore_page(request):
    if not is_customer(request.user):
        return _locked(request)
    photo_services.purge_expired_projects(user=request.user)
    projects = list(photo_services.active_projects(request.user).select_related('owner'))
    current = None
    requested = request.GET.get('project')
    if requested and requested.isdigit():
        current = next((p for p in projects if p.pk == int(requested)), None)
    if current is None and projects and not request.GET.get('new'):
        current = projects[0]
    status = photo_engine.engine_status()
    limit_reached = len(projects) >= photo_services.max_projects()
    return render(request, 'filestore/photo_restore.html', {
        'projects': projects,
        'current': current,
        'current_json': project_json(current) if current else None,
        'defaults': photo_services.DEFAULT_SETTINGS,
        'engine': status,
        'max_projects': photo_services.max_projects(),
        'max_upload_mb': photo_services.max_upload_bytes() // (1024 * 1024),
        'max_megapixels': photo_services.max_input_pixels() // 1_000_000,
        'limit_reached': limit_reached,
        'show_limit': limit_reached and request.GET.get('limit') == '1',
    })


@login_required
@require_POST
def restore_upload(request):
    if not is_customer(request.user):
        return _locked(request)
    uploaded = request.FILES.get('photo')
    if uploaded is None:
        messages.error(request, 'Choose a photo to upload.')
        return redirect('polls:restore')
    try:
        project = photo_services.create_project(request.user, uploaded)
    except photo_services.ProjectLimitReached as exc:
        messages.error(request, str(exc))
        return redirect(f'{reverse("polls:restore")}?limit=1')
    except photo_services.PhotoRestoreError as exc:
        messages.error(request, str(exc))
        return redirect('polls:restore')
    return redirect(f'{reverse("polls:restore")}?project={project.pk}')


@login_required
@require_GET
def restore_status(request, pk):
    if not is_customer(request.user):
        return JsonResponse({'error': 'Customers only.'}, status=403)
    project = _owned(request, pk)
    if project.expires_at <= timezone.now():
        return JsonResponse({'error': 'This project has expired.'}, status=410)
    return JsonResponse(project_json(project))


@login_required
@require_POST
def restore_run(request, pk, kind):
    if not is_customer(request.user):
        return JsonResponse({'error': 'Customers only.'}, status=403)
    if kind not in photo_services.KINDS:
        raise Http404('Unknown job')
    project = _owned(request, pk)
    if project.expires_at <= timezone.now():
        return JsonResponse({'error': 'This project has expired.'}, status=410)
    try:
        payload = json.loads(request.body or b'{}')
        options = photo_services.validate_settings(payload.get('settings'))
    except (ValueError, AttributeError) as exc:
        message = str(exc) if isinstance(exc, photo_services.PhotoRestoreError) else 'Invalid settings.'
        return JsonResponse({'error': message}, status=400)
    project = photo_services.request_run(project, kind, options)
    return JsonResponse(project_json(project))


@login_required
@require_GET
def restore_file(request, pk, kind):
    if not is_customer(request.user):
        raise Http404('Not found')
    if kind not in photo_services.FILE_LABELS:
        raise Http404('Unknown file')
    project = _owned(request, pk)
    path = photo_services.file_path(project, kind)
    if project.expires_at <= timezone.now() or not path.is_file():
        raise Http404('File not available')
    response = FileResponse(
        open(path, 'rb'),
        as_attachment=bool(request.GET.get('download')),
        filename=photo_services.download_name(project, kind),
    )
    response['Cache-Control'] = 'private, max-age=0, must-revalidate'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
@require_POST
def restore_delete(request, pk):
    if not is_customer(request.user):
        return _locked(request)
    project = _owned(request, pk)
    name = project.original_name
    photo_services.delete_project(project)
    messages.success(request, f'Project "{name}" was deleted.')
    target = request.POST.get('next')
    if target == 'limit':
        return redirect(f'{reverse("polls:restore")}?limit=1&new=1')
    return redirect('polls:restore')
