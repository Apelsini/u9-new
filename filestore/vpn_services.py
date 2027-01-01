"""VPN accounts, Xray configs and client links.

Every user gets slot N = their user ID, reserved ahead of time. Only active customers are
written into the server config, so a reserved key of a non-customer is rejected by Xray.
"""
import base64
import hashlib
import json
import platform
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import F, Max
from django.utils import timezone

from . import services
from .models import VpnAccount, _vpn_feed_token

BLOCKED_NETWORKS = [
    '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
    '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/4', '240.0.0.0/4',
    '::1/128', 'fc00::/7', 'fe80::/10',
]
BLOCKED_PORTS = '25,465,587'
CLIENT_SOCKS_PORT = 10808
CLIENT_HTTP_PORT = 10809
HEARTBEAT_STALE_SECONDS = 60


def can_use_vpn(user):
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def engine_dir():
    return Path(settings.VPN_ENGINE_DIR)


def xray_path():
    return engine_dir() / 'xray'


def runtime_dir():
    path = Path(settings.BASE_DIR) / 'tmp' / 'vpn'
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path():
    return runtime_dir() / 'server.json'


def status_path():
    return runtime_dir() / 'status.json'


def heartbeat_path():
    return services.storage_root() / '.vpn_worker.heartbeat'


def worker_alive(now=None):
    try:
        age = (now or time.time()) - heartbeat_path().stat().st_mtime
    except OSError:
        return False
    return age <= HEARTBEAT_STALE_SECONDS


def worker_status():
    try:
        return json.loads(status_path().read_text())
    except (OSError, ValueError):
        return {}


def xray_asset_name():
    machine = platform.machine().lower()
    if machine in ('aarch64', 'arm64'):
        return 'Xray-linux-arm64-v8a.zip'
    return 'Xray-linux-64.zip'


def reserve(user):
    """Return the user's account, creating or claiming slot = user.id."""
    account, created = VpnAccount.objects.get_or_create(slot=user.id, defaults={'user': user})
    if not created and account.user_id != user.id:
        if account.user_id is None:
            account.user = user
            account.save(update_fields=['user'])
        else:
            raise ValueError(f'VPN slot {user.id} belongs to another user')
    return account


def sync_accounts():
    """Pre-create the whole slot pool and link every existing user to slot = their ID."""
    highest_user = User.objects.aggregate(top=Max('id'))['top'] or 0
    pool = max(settings.VPN_MAX_ACCOUNTS, highest_user)
    existing = set(VpnAccount.objects.values_list('slot', flat=True))
    missing = [VpnAccount(slot=n) for n in range(1, pool + 1) if n not in existing]
    VpnAccount.objects.bulk_create(missing, batch_size=500, ignore_conflicts=True)
    linked = VpnAccount.objects.filter(
        user__isnull=True, slot__in=User.objects.values('id'),
    ).update(user_id=F('slot'))
    return {
        'pool': pool,
        'created': len(missing),
        'linked': linked,
        'reserved': VpnAccount.objects.filter(user__isnull=False).count(),
        'active': active_accounts().count(),
    }


def active_accounts():
    return VpnAccount.objects.filter(user__is_active=True, user__is_staff=True).order_by('slot')


def rotate(account):
    account.key = uuid.uuid4()
    account.feed_token = _vpn_feed_token()
    account.rotated_at = timezone.now()
    account.save(update_fields=['key', 'feed_token', 'rotated_at'])
    return account


def server_config(keys):
    """keys: iterable of (slot, uuid). Returns the Xray server config as a dict."""
    return {
        'log': {'loglevel': 'warning', 'access': 'none'},
        'inbounds': [{
            'tag': 'u9-vpn',
            'listen': '127.0.0.1',
            'port': settings.VPN_LOCAL_PORT,
            'protocol': 'vless',
            'settings': {
                'clients': [{'id': str(key), 'email': f'slot{slot}'} for slot, key in keys],
                'decryption': 'none',
            },
            'streamSettings': {
                'network': 'xhttp',
                'xhttpSettings': {'path': settings.VPN_PATH, 'mode': 'auto'},
            },
            'sniffing': {'enabled': True, 'destOverride': ['http', 'tls', 'quic'], 'routeOnly': True},
        }],
        'outbounds': [
            {'tag': 'direct', 'protocol': 'freedom', 'settings': {'domainStrategy': 'UseIPv4'}},
            {'tag': 'block', 'protocol': 'blackhole'},
        ],
        'routing': {
            'domainStrategy': 'IPIfNonMatch',
            'rules': [
                {'type': 'field', 'ip': BLOCKED_NETWORKS, 'outboundTag': 'block'},
                {'type': 'field', 'port': BLOCKED_PORTS, 'outboundTag': 'block'},
            ],
        },
    }


def keys_digest(keys):
    return hashlib.sha256(json.dumps([[s, str(k)] for s, k in keys]).encode()).hexdigest()


def _label(account):
    name = account.user.username if account.user_id else f'slot {account.slot}'
    return f'U9 VPN - {name}'


def client_link(account):
    host = settings.VPN_PUBLIC_HOST
    query = '&'.join([
        'encryption=none', 'security=tls', f'sni={host}', 'fp=chrome', 'type=xhttp',
        f'host={host}', f'path={quote(settings.VPN_PATH, safe="")}', 'mode=packet-up',
    ])
    return f'vless://{account.key}@{host}:{settings.VPN_PUBLIC_PORT}?{query}#{quote(_label(account))}'


def client_config(account):
    host = settings.VPN_PUBLIC_HOST
    return {
        'remarks': _label(account),
        'log': {'loglevel': 'warning'},
        'inbounds': [
            {'tag': 'socks', 'listen': '127.0.0.1', 'port': CLIENT_SOCKS_PORT, 'protocol': 'socks',
             'settings': {'udp': True}, 'sniffing': {'enabled': True, 'destOverride': ['http', 'tls']}},
            {'tag': 'http', 'listen': '127.0.0.1', 'port': CLIENT_HTTP_PORT, 'protocol': 'http'},
        ],
        'outbounds': [
            {
                'tag': 'proxy',
                'protocol': 'vless',
                'settings': {
                    'address': host, 'port': settings.VPN_PUBLIC_PORT,
                    'id': str(account.key), 'encryption': 'none',
                },
                'streamSettings': {
                    'network': 'xhttp',
                    'security': 'tls',
                    'tlsSettings': {'serverName': host, 'fingerprint': 'chrome'},
                    'xhttpSettings': {'host': host, 'path': settings.VPN_PATH, 'mode': 'packet-up'},
                },
            },
            {'tag': 'direct', 'protocol': 'freedom'},
        ],
        'routing': {'rules': [
            {'type': 'field', 'ip': BLOCKED_NETWORKS, 'outboundTag': 'direct'},
        ]},
    }


def feed_body(account):
    return base64.b64encode((client_link(account) + '\n').encode()).decode()


def qr_svg(text):
    import qrcode
    import qrcode.image.svg

    image = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    svg = image.to_string(encoding='unicode')
    return svg[svg.index('<svg'):]


def pool_stats():
    return {
        'reserved': VpnAccount.objects.filter(user__isnull=False).count(),
        'pool': VpnAccount.objects.count(),
        'active': active_accounts().count(),
    }
