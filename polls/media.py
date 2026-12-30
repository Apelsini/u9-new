"""First-party QR rendering and cached site-snapshot endpoints."""
from io import BytesIO

import qrcode
from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Urlentry
from .snapshots import generate_snapshot, snapshot_file


@require_GET
def qr_code_image(request, short_code):
    entry = get_object_or_404(Urlentry, url_short=short_code)
    destination = f"{settings.PUBLIC_SITE_URL.rstrip('/')}{reverse('polls:short', args=[entry.url_short])}"
    code = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=5, border=4)
    code.add_data(destination)
    code.make(fit=True)
    image = code.make_image(fill_color='#17141f', back_color='#fffdf7')
    output = BytesIO()
    image.save(output, format='PNG')
    response = HttpResponse(output.getvalue(), content_type='image/png')
    response['Cache-Control'] = 'public, max-age=86400'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@require_GET
def snapshot_image(request, pk):
    entry = get_object_or_404(Urlentry, pk=pk)
    path = snapshot_file(entry.snapshot)
    if path is None:
        relative_name = generate_snapshot(entry.url_text, entry.url_short)
        if relative_name is None:
            return HttpResponse('Snapshot renderer unavailable for this destination.', status=503, content_type='text/plain; charset=utf-8')
        entry.snapshot = relative_name
        entry.save(update_fields=['snapshot'])
        path = snapshot_file(relative_name)
    if path is None:
        return HttpResponse('Snapshot could not be stored.', status=503, content_type='text/plain; charset=utf-8')
    response = FileResponse(path.open('rb'), content_type='image/png')
    response['Cache-Control'] = 'public, max-age=86400'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response
