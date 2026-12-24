"""Offline IP-to-country lookup built on the public RIR delegation files.

Drop-in replacement for the `iptocc` package used by this project. The PyPI
package imports pandas/numpy, which loads OpenBLAS and tries to spawn one
thread per CPU core. On shared cPanel hosting (CloudLinux LVE/RLIMIT_NPROC)
that fails with "OpenBLAS blas_thread_init: pthread_create failed ... Resource
temporarily unavailable" and the request/management command dies.

This module only uses the Python standard library:
  * RIR "delegated-*-extended-latest" files are downloaded once and cached in
    ``iptocc_cache/`` (7 days), then parsed into sorted ranges for bisect lookup.
  * Lookups take microseconds and never spawn threads.

Public API mirrors iptocc 2.x used by the app:
    get_country_code("8.8.8.8") -> "US"
    get_country("8.8.8.8") -> "US"   (country name list is not bundled; returns code)
    load_rir_databases()             -> warm the cache (e.g. during deployment)
"""
import bisect
import ipaddress
import os
import threading
import time
import urllib.request

SOURCES = (
    'https://ftp.afrinic.net/pub/stats/afrinic/delegated-afrinic-extended-latest',
    'https://ftp.apnic.net/stats/apnic/delegated-apnic-extended-latest',
    'https://ftp.arin.net/pub/stats/arin/delegated-arin-extended-latest',
    'https://ftp.lacnic.net/pub/stats/lacnic/delegated-lacnic-extended-latest',
    'https://ftp.ripe.net/pub/stats/ripencc/delegated-ripencc-extended-latest',
)
CACHE_DIR = os.environ.get(
    'IPT_OCC_CACHE_DIR',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'iptocc_cache'),
)
CACHE_MAX_AGE = 7 * 24 * 3600
DOWNLOAD_TIMEOUT = 15

# Sub-delegations and transfers occasionally overlap in the extended files; the
# lookup tables below are trimmed to non-overlapping intervals after loading.
_ALLOWED_STATUSES = ('allocated', 'assigned')


class CountryCodeNotFound(Exception):
    pass


class CountryNotFound(Exception):
    pass


_lock = threading.Lock()
_loaded = False
_v4_starts = []
_v4_ends = []
_v4_codes = []
_v6_networks = []
_v6_codes = []


def _cache_path(url):
    return os.path.join(CACHE_DIR, url.rsplit('/', 1)[-1])


def _read_source(url, refresh=False):
    path = _cache_path(url)
    is_fresh = os.path.exists(path) and (time.time() - os.path.getmtime(path) < CACHE_MAX_AGE)
    if is_fresh and not refresh:
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as cached:
                return cached.read()
        except OSError:
            pass
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'u9.by-iptocc/1.0'})
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
            data = response.read().decode('utf-8', errors='replace')
        os.makedirs(CACHE_DIR, exist_ok=True)
        temp_path = path + '.tmp'
        with open(temp_path, 'w', encoding='utf-8') as cached:
            cached.write(data)
        os.replace(temp_path, path)
        return data
    except Exception:
        # Network problems must not break a web request; fall back to any cached copy.
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as cached:
                return cached.read()
        except OSError:
            return ''


def _load(refresh=False):
    global _loaded
    if _loaded and not refresh:
        return
    with _lock:
        if _loaded and not refresh:
            return
        v4 = []
        v6 = []
        for url in SOURCES:
            text = _read_source(url, refresh=refresh)
            for line in text.splitlines():
                if not line or line.startswith('#'):
                    continue
                parts = line.split('|')
                if len(parts) < 7:
                    continue
                country, record_type, start, value, status = (
                    parts[1].strip(), parts[2].strip(), parts[3].strip(),
                    parts[4].strip(), parts[6].strip(),
                )
                if not country or country == '*' or record_type not in ('ipv4', 'ipv6'):
                    continue
                if status not in _ALLOWED_STATUSES:
                    continue
                try:
                    if record_type == 'ipv4':
                        first = int(ipaddress.IPv4Address(start))
                        last = first + int(value) - 1
                        v4.append((first, last, country))
                    else:
                        v6.append((ipaddress.IPv6Network('%s/%s' % (start, value), strict=False), country))
                except ValueError:
                    continue

        v4.sort(key=lambda item: item[0])
        merged = []
        for first, last, country in v4:
            if merged and first <= merged[-1][1]:
                if last > merged[-1][1]:
                    merged[-1] = (merged[-1][0], last, merged[-1][2])
                continue
            merged.append((first, last, country))

        _v4_starts.clear()
        _v4_ends.clear()
        _v4_codes.clear()
        _v6_networks.clear()
        _v6_codes.clear()
        _v4_starts.extend(item[0] for item in merged)
        _v4_ends.extend(item[1] for item in merged)
        _v4_codes.extend(item[2] for item in merged)
        _v6_networks.extend(item[0] for item in v6)
        _v6_codes.extend(item[1] for item in v6)
        _loaded = True


def load_rir_databases(refresh=False):
    """Load (and if needed download) the RIR delegation data."""
    _load(refresh=refresh)


def get_country_code(address):
    """Return the ISO 3166-1 alpha-2 country code for an IPv4/IPv6 address string."""
    try:
        ip = ipaddress.ip_address(str(address).strip())
    except ValueError as exc:
        raise CountryCodeNotFound(str(address)) from exc
    _load()
    if isinstance(ip, ipaddress.IPv4Address):
        number = int(ip)
        index = bisect.bisect_right(_v4_starts, number) - 1
        if index >= 0 and number <= _v4_ends[index]:
            return _v4_codes[index]
        raise CountryCodeNotFound(str(address))
    for network, country in zip(_v6_networks, _v6_codes):
        if ip in network:
            return country
    raise CountryCodeNotFound(str(address))


def get_country(address):
    """Return the country code for an address (kept for API compatibility)."""
    try:
        return get_country_code(address)
    except CountryCodeNotFound as exc:
        raise CountryNotFound(str(address)) from exc
