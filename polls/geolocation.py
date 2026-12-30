"""Cached city-level IP geolocation backed by the HTTPS ipwho.is API."""
import ipaddress
from datetime import timedelta
from urllib.parse import quote

import requests
from django.utils import timezone

from .models import IpLocationCache

API_BASE = 'https://ipwho.is/'
CACHE_TTL = timedelta(days=30)
ERROR_TTL = timedelta(hours=1)
TIMEOUT = (1.0, 1.5)


def _unknown():
    return {'city': '', 'country': '', 'location': 'Unknown'}


def _location(city, country):
    city = str(city or '').strip()[:100]
    country = str(country or '').strip()[:100]
    label = ', '.join(value for value in (city, country) if value) or 'Unknown'
    return {'city': city, 'country': country, 'location': label}


def location_for_ip(value):
    """Resolve one public address immediately and reuse its result for 30 days."""
    try:
        address = ipaddress.ip_address(str(value or '').strip())
    except ValueError:
        return _unknown()
    if not address.is_global:
        return _unknown()
    normalized_ip = str(address)
    now = timezone.now()
    cached = IpLocationCache.objects.filter(ip=normalized_ip, expires_at__gt=now).first()
    if cached:
        return _location(cached.city, cached.country)

    result = _unknown()
    ttl = ERROR_TTL
    try:
        response = requests.get(
            f'{API_BASE}{quote(normalized_ip, safe="")}',
            params={'fields': 'success,city,country'},
            headers={'Accept': 'application/json', 'User-Agent': 'u9.by-link-statistics/1.0'},
            timeout=TIMEOUT,
            allow_redirects=False,
        )
        if response.status_code == 200:
            payload = response.json()
            if isinstance(payload, dict) and payload.get('success') is True:
                result = _location(payload.get('city'), payload.get('country'))
                ttl = CACHE_TTL
    except (requests.RequestException, ValueError, TypeError):
        pass

    IpLocationCache.objects.update_or_create(
        ip=normalized_ip,
        defaults={
            'city': result['city'],
            'country': result['country'],
            'expires_at': now + ttl,
        },
    )
    return result
