import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from . import translator_services, translator_site
from .models import TranslationJob
from .torrent_views import is_customer
from .translator_engine import LANGUAGES, engine_status
from .translator_worker import worker_alive


def _locked(request):
    return render(request, 'filestore/translator_locked.html', status=403)


def _jobs(user):
    return TranslationJob.objects.filter(owner=user).select_related('result_file__share_link').order_by('-created_at')[:20]


@login_required
@require_GET
def translator_page(request):
    if not is_customer(request.user):
        return _locked(request)
    jobs = [translator_services.job_payload(job) for job in _jobs(request.user)]
    status = engine_status()
    return render(request, 'filestore/translator.html', {
        'engine': status,
        'engine_ready': bool(status['runtime']) and all(status['models'].values()),
        'worker_up': worker_alive(),
        'jobs_json': jobs,
        'languages': LANGUAGES,
        'max_upload_mb': translator_services.max_upload_bytes() // (1024 * 1024),
        'max_text_chars': translator_services.MAX_TEXT_CHARS,
        'max_active_jobs': translator_services.max_active_jobs(),
        'max_site_chars': translator_services.max_site_chars(),
        'active_tab': request.GET.get('tab') if request.GET.get('tab') in ('documents', 'website') else 'text',
    })


@login_required
@require_POST
def translator_text(request):
    if not is_customer(request.user):
        return JsonResponse({'error': 'Customers only.'}, status=403)
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Bad request.'}, status=400)
    text = body.get('text', '')
    target = body.get('target', 'auto')
    if not isinstance(text, str) or target not in ('auto', *LANGUAGES):
        return JsonResponse({'error': 'Bad request.'}, status=400)
    if len(text) > translator_services.MAX_TEXT_CHARS:
        return JsonResponse({'error': f'Text is limited to {translator_services.MAX_TEXT_CHARS:,} characters.'}, status=400)
    try:
        return JsonResponse(translator_services.translate_text(text, target))
    except translator_services.TranslatorUnavailable as exc:
        return JsonResponse({'error': str(exc)}, status=503)


@login_required
@require_POST
def translator_upload(request):
    if not is_customer(request.user):
        return _locked(request)
    upload = request.FILES.get('document')
    target = request.POST.get('target', '')
    wants_json = request.headers.get('x-requested-with') == 'fetch'
    if upload is None:
        error = 'Choose a document to upload.'
    else:
        try:
            job = translator_services.create_job(request.user, upload, target)
        except ValueError as exc:
            error = str(exc)
        else:
            if wants_json:
                return JsonResponse({'job': translator_services.job_payload(job)})
            messages.success(request, f'{job.original_name} is queued for translation.')
            return redirect(f"{reverse('polls:translator')}?tab=documents")
    if wants_json:
        return JsonResponse({'error': error}, status=400)
    messages.error(request, error)
    return redirect(f"{reverse('polls:translator')}?tab=documents")


@login_required
@require_GET
def translator_status(request):
    if not is_customer(request.user):
        return JsonResponse({'error': 'Customers only.'}, status=403)
    return JsonResponse({
        'worker_alive': worker_alive(),
        'jobs': [translator_services.job_payload(job) for job in _jobs(request.user)],
    })


@login_required
@require_GET
def translator_website(request):
    """The translated copy of a web page, with the U9 translation panel on top if asked for."""
    if not is_customer(request.user):
        return _locked(request)
    raw_url = request.GET.get('url', '')
    if not raw_url.strip():
        return redirect(f"{reverse('polls:translator')}?tab=website")
    target = request.GET.get('tl', 'ru')
    if target not in LANGUAGES:
        target = 'ru'
    try:
        url = translator_site.normalize_url(raw_url)
        result = translator_site.render_site(
            url, target,
            panel=request.GET.get('panel') == '1',
            original=request.GET.get('view') == 'original',
        )
    except translator_site.SiteError as exc:
        return render(request, 'filestore/translator_website_error.html', {
            'error': str(exc),
            'url': raw_url,
            'target': target,
        }, status=exc.status)
    if result.redirect:
        return redirect(result.url)
    return translator_site.protect(HttpResponse(result.html, content_type='text/html; charset=utf-8'))


@login_required
@require_POST
def translator_delete(request, pk):
    if not is_customer(request.user):
        return JsonResponse({'error': 'Customers only.'}, status=403)
    job = get_object_or_404(TranslationJob, pk=pk, owner=request.user)
    translator_services.delete_job(job)
    if request.headers.get('x-requested-with') == 'fetch':
        return JsonResponse({'ok': True})
    return redirect(f"{reverse('polls:translator')}?tab=documents")
