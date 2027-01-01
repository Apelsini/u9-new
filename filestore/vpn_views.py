import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import vpn_services
from .models import VpnAccount


def _account_or_none(user):
    try:
        return vpn_services.reserve(user)
    except ValueError:
        return None


@login_required
@require_GET
@never_cache
def vpn_page(request):
    account = _account_or_none(request.user)
    if not vpn_services.can_use_vpn(request.user) or account is None:
        return render(request, 'filestore/vpn_locked.html', {'account': account}, status=403)
    link = vpn_services.client_link(account)
    status = vpn_services.worker_status()
    return render(request, 'filestore/vpn.html', {
        'account': account,
        'link': link,
        'qr_svg': vpn_services.qr_svg(link),
        'feed_url': request.build_absolute_uri(reverse('polls:vpn_feed', args=[account.feed_token])),
        'engine_ready': vpn_services.xray_path().exists(),
        'worker_up': vpn_services.worker_alive() and status.get('running'),
        'stats': vpn_services.pool_stats() if request.user.is_superuser else None,
        'host': settings.VPN_PUBLIC_HOST,
        'xray_version': settings.VPN_XRAY_VERSION,
    })


@login_required
@require_GET
def vpn_config(request):
    account = _account_or_none(request.user)
    if not vpn_services.can_use_vpn(request.user) or account is None:
        return HttpResponse('Customers only.', status=403, content_type='text/plain')
    name = f'u9-vpn-{request.user.username}'
    if request.GET.get('format') == 'txt':
        response = HttpResponse(vpn_services.client_link(account) + '\n', content_type='text/plain; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{name}.txt"'
    else:
        body = json.dumps(vpn_services.client_config(account), indent=2)
        response = HttpResponse(body, content_type='application/json')
        response['Content-Disposition'] = f'attachment; filename="{name}.json"'
    response['Cache-Control'] = 'no-store'
    return response


@login_required
@require_POST
def vpn_rotate(request):
    account = _account_or_none(request.user)
    if not vpn_services.can_use_vpn(request.user) or account is None:
        return HttpResponse('Customers only.', status=403, content_type='text/plain')
    vpn_services.rotate(account)
    messages.success(request, 'Your VPN key was replaced. Import the new link on every device; the old one stops working in a few seconds.')
    return redirect('polls:vpn')


@require_GET
@never_cache
def vpn_feed(request, token):
    """Subscription URL for VPN apps. Only serves keys that are currently allowed to connect."""
    account = VpnAccount.objects.select_related('user').filter(feed_token=token).first()
    if account is None or not vpn_services.can_use_vpn(account.user):
        raise Http404
    response = HttpResponse(vpn_services.feed_body(account), content_type='text/plain; charset=utf-8')
    response['profile-title'] = 'U9 VPN'
    response['profile-update-interval'] = '12'
    response['Cache-Control'] = 'no-store'
    response['X-Robots-Tag'] = 'noindex'
    return response
