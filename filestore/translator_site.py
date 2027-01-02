"""Translate a whole web page through the U9 server, the way Google's website translator does.

The page is fetched on the server (public addresses on ports 80/443 only, every redirect checked,
and each connection pinned to the address that was checked, so DNS rebinding cannot reach the
local network). Its markup is streamed through a rewriter that drops scripts, frames and event
handlers, makes every resource URL absolute, keeps links inside the translator and collects the
visible text, which the translator worker then translates in one batch.

The result is served with a CSP ``sandbox`` without ``allow-scripts``: the page gets an opaque
origin and nothing in it can run, so foreign markup never reaches u9.by cookies or pages. Sites
that build their content with JavaScript therefore show what their HTML contains.
"""
import codecs
import html
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urldefrag, urlencode, urljoin, urlsplit, urlunsplit

import requests
from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from . import translator_services
from .translator_engine import LANGUAGES, detect_language, other_language

MAX_URL_LENGTH = 2048
ALLOWED_PORTS = {80, 443}
MAX_REDIRECTS = 5
CONNECT_TIMEOUT_SECONDS = 6
READ_TIMEOUT_SECONDS = 12
FETCH_DEADLINE_SECONDS = 25
HTML_TYPES = ('text/html', 'application/xhtml+xml')
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0 Safari/537.36 U9-Translator/1.0 (+https://u9.by/tools/translator/)'
)

CONTENT_SECURITY_POLICY = '; '.join([
    'sandbox allow-popups allow-popups-to-escape-sandbox',
    "default-src 'none'",
    'img-src * data: blob:',
    'media-src * data: blob:',
    "style-src * 'unsafe-inline'",
    'font-src * data:',
    "script-src 'none'",
    "object-src 'none'",
    "frame-src 'none'",
    "connect-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
])

BAR_TEXT = {
    'ru': {
        'name': 'Переводчик',
        'langs': {'en': 'английский', 'ru': 'русский'},
        'translation': 'Перевод',
        'original': 'Оригинал',
        'open': 'Открыть оригинальный сайт',
        'hide': 'Скрыть панель',
        'mode': 'Показать страницу',
        'truncated': 'Переведено только начало страницы.',
        'same': 'Страница уже на русском языке.',
        'unavailable': 'Перевод недоступен: {}',
    },
    'en': {
        'name': 'Translator',
        'langs': {'en': 'English', 'ru': 'Russian'},
        'translation': 'Translation',
        'original': 'Original',
        'open': 'Open the original site',
        'hide': 'Hide panel',
        'mode': 'Show the page as',
        'truncated': 'Only the beginning of the page was translated.',
        'same': 'The page is already in English.',
        'unavailable': 'Translation unavailable: {}',
    },
}


class SiteError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def max_page_bytes():
    return getattr(settings, 'TRANSLATOR_SITE_MAX_MB', 3) * 1024 * 1024


# ---------------------------------------------------------------------------- addresses


def normalize_url(raw):
    """Return a fetchable http(s) URL without its fragment, or raise SiteError."""
    url = (raw or '').strip()
    if not url:
        raise SiteError('Enter the address of a web page.', 400)
    if len(url) > MAX_URL_LENGTH:
        raise SiteError('That address is too long.', 400)
    if re.search(r'[\x00-\x1f\x7f]', url):
        raise SiteError('That does not look like a web address.', 400)
    if not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', url):
        url = 'https://' + url.lstrip('/')
    parts = urlsplit(url)
    if parts.scheme.lower() not in ('http', 'https'):
        raise SiteError('Only http:// and https:// pages can be translated.', 400)
    if parts.username is not None or parts.password is not None:
        raise SiteError('Addresses with a user name or password are not supported.', 400)
    if not parts.hostname:
        raise SiteError('That does not look like a web address.', 400)
    try:
        port = parts.port
    except ValueError as exc:
        raise SiteError('That does not look like a web address.', 400) from exc
    if port is not None and port not in ALLOWED_PORTS:
        raise SiteError('Only sites on the standard web ports (80 and 443) can be translated.', 400)
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or '/', parts.query, ''))


NAT64 = ipaddress.ip_network('64:ff9b::/96')


def is_public_ip(ip):
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.sixtofour:
            ip = ip.sixtofour
        elif ip.teredo:
            return False
        elif ip in NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def resolve_public(host, port):
    """The first address of ``host``; raises SiteError when any address is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise SiteError(f'Could not find the site {host}.') from exc
    addresses = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split('%', 1)[0])
        if not is_public_ip(ip):
            raise SiteError('This address points to a private or local network, so it cannot be translated.', 400)
        addresses.append(str(ip))
    if not addresses:
        raise SiteError(f'Could not find the site {host}.')
    return addresses[0]


class _PinnedConnectionMixin:
    """Connect to the checked address; TLS SNI and certificate checks still use the host name."""

    def _new_conn(self):
        self._dns_host = resolve_public(self._dns_host, self.port)
        return super()._new_conn()


class PinnedHTTPConnection(_PinnedConnectionMixin, HTTPConnection):
    pass


class PinnedHTTPSConnection(_PinnedConnectionMixin, HTTPSConnection):
    pass


class PinnedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = PinnedHTTPConnection


class PinnedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = PinnedHTTPSConnection


class PinnedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            'http': PinnedHTTPConnectionPool,
            'https': PinnedHTTPSConnectionPool,
        }


# ---------------------------------------------------------------------------- fetching


@dataclass
class Page:
    url: str
    body: bytes
    content_type: str
    is_html: bool


def _session():
    session = requests.Session()
    session.trust_env = False
    adapter = PinnedAdapter(max_retries=0)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def fetch(url, target):
    """Download ``url`` (following checked redirects); non-HTML answers come back without a body."""
    deadline = time.monotonic() + FETCH_DEADLINE_SECONDS
    headers = {
        'User-Agent': USER_AGENT,
        'Accept': 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.5',
        'Accept-Language': f'{other_language(target)},*;q=0.5',
    }
    with _session() as session:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            current = normalize_url(current)
            try:
                response = session.get(
                    current, headers=headers, stream=True, allow_redirects=False,
                    timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
                )
            except requests.exceptions.SSLError as exc:
                raise SiteError('The site has an invalid HTTPS certificate.') from exc
            except requests.Timeout as exc:
                raise SiteError('The site took too long to answer.') from exc
            except requests.RequestException as exc:
                raise SiteError('Could not connect to the site.') from exc
            if response.is_redirect:
                location = response.headers.get('location', '')
                response.close()
                current = urljoin(current, location)
                continue
            break
        else:
            raise SiteError('The site redirected too many times.')

        with response:
            content_type = response.headers.get('content-type', '')
            mime = content_type.split(';', 1)[0].strip().lower()
            if mime and mime not in HTML_TYPES:
                return Page(current, b'', content_type, False)
            chunks, size = [], 0
            try:
                for chunk in response.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > max_page_bytes():
                        raise SiteError(f'The page is larger than {max_page_bytes() // (1024 * 1024)} MB.')
                    if time.monotonic() > deadline:
                        raise SiteError('The site took too long to send the page.')
                    chunks.append(chunk)
            except requests.RequestException as exc:
                raise SiteError('The connection to the site broke off.') from exc
    return Page(current, b''.join(chunks), content_type, True)


META_CHARSET = re.compile(rb'<meta[^>]+charset\s*=\s*["\']?\s*([a-zA-Z0-9_.:-]+)', re.I)
HEADER_CHARSET = re.compile(r'charset\s*=\s*["\']?([\w.:-]+)', re.I)


def _codec(name):
    try:
        return codecs.lookup(name).name
    except (LookupError, TypeError):
        return None


def decode_page(body, content_type=''):
    if body.startswith(codecs.BOM_UTF8):
        return body[len(codecs.BOM_UTF8):].decode('utf-8', errors='replace')
    match = HEADER_CHARSET.search(content_type or '')
    encoding = _codec(match.group(1)) if match else None
    if not encoding:
        meta = META_CHARSET.search(body[:8192])
        encoding = _codec(meta.group(1).decode('ascii', 'ignore')) if meta else None
    if not encoding:
        try:
            return body.decode('utf-8')
        except UnicodeDecodeError:
            from charset_normalizer import from_bytes

            best = from_bytes(body[:200_000]).best()
            encoding = best.encoding if best else 'windows-1251'
    return body.decode(encoding, errors='replace')


# ---------------------------------------------------------------------------- rewriting

DROP_WITH_CONTENT = {'script', 'iframe', 'frame', 'frameset', 'object', 'applet', 'portal', 'noembed'}
DROP_VOID = {'base', 'embed', 'param'}
UNWRAP = {'noscript', 'noframes'}
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
NO_TRANSLATE = {'style', 'pre', 'code', 'kbd', 'samp', 'var', 'textarea', 'math'}
KEEP_LINK_RELS = {'stylesheet', 'icon', 'shortcut', 'apple-touch-icon', 'apple-touch-icon-precomposed', 'mask-icon'}
DROP_LINK_RELS = {'preload', 'modulepreload', 'prefetch', 'prerender', 'preconnect', 'dns-prefetch', 'manifest', 'import', 'serviceworker'}
DROP_META_EQUIV = {'refresh', 'content-security-policy', 'content-security-policy-report-only', 'set-cookie', 'content-type'}
DROP_ATTRS = {'srcdoc', 'formaction', 'ping', 'nonce', 'integrity', 'crossorigin', 'manifest'}
RESOURCE_ATTRS = {'src', 'poster', 'background', 'action', 'cite', 'longdesc', 'data'}
TRANSLATE_ATTRS = {'alt', 'title', 'placeholder', 'aria-label'}
BUTTON_INPUTS = {'submit', 'button', 'reset'}
LAZY_SRC_ATTRS = ('data-src', 'data-lazy-src', 'data-original')

LETTER = re.compile(r'[^\W\d_]')
SPACES = re.compile(r'\s+')
SCHEME = re.compile(r'^([a-zA-Z][a-zA-Z0-9+.-]*):')
URL_CONTROL = re.compile(r'[\x00-\x20\x7f]+')
CSS_URL = re.compile(r'url\(\s*([\'"]?)(.*?)\1\s*\)', re.I | re.S)
CSS_IMPORT = re.compile(r'@import\s+([\'"])(.*?)\1', re.I)
UNSAFE_URL_CHARS = {'<': '%3C', '>': '%3E', '"': '%22', "'": '%27', ' ': '%20', '\\': '%5C', '`': '%60'}

HEAD_MARK = object()
BODY_MARK = object()


@dataclass
class _Slot:
    index: int
    lead: str
    trail: str


def _quote_url(url):
    return ''.join(UNSAFE_URL_CHARS.get(char, char) for char in url)


def _split_space(text):
    core = text.strip()
    if not core:
        return text, '', ''
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    return text[:start], SPACES.sub(' ', core), text[end:]


class PageRewriter(HTMLParser):
    """Stream the page into output pieces, with translatable text collected into slots."""

    # Parse <noscript>, <iframe> and friends as markup: their content is unwrapped or dropped.
    CDATA_CONTENT_ELEMENTS = ('script', 'style')

    def __init__(self, page_url, link_for, lang=None):
        super().__init__(convert_charrefs=True)
        self.page_url = urldefrag(page_url)[0]
        self.base = self.page_url
        self.link_for = link_for
        self.lang = lang
        self.out = []
        self.texts = []
        self._text_index = {}
        self.stack = []
        self.skip = None
        self._base_seen = False
        self._doctype_at = None
        self._head_marked = False
        self._body_marked = False

    # -- helpers

    def _slot(self, text):
        lead, core, trail = _split_space(text)
        if core not in self._text_index:
            self._text_index[core] = len(self.texts)
            self.texts.append(core)
        return _Slot(self._text_index[core], lead, trail)

    def _absolute(self, value, allow_data=False):
        value = value.strip()
        scheme = SCHEME.match(URL_CONTROL.sub('', value))
        if scheme:
            name = scheme.group(1).lower()
            if name in ('http', 'https'):
                return _quote_url(urljoin(self.base, value))
            if name in ('mailto', 'tel', 'sms'):
                return _quote_url(value)
            if name == 'data' and allow_data:
                return _quote_url(value)
            return None
        return _quote_url(urljoin(self.base, value))

    def _href(self, tag, value):
        value = value.strip()
        if not value or value.startswith('#'):
            return value
        absolute = self._absolute(value)
        if absolute is None:
            return None
        if tag not in ('a', 'area') or urlsplit(absolute).scheme not in ('http', 'https'):
            return absolute
        target, fragment = urldefrag(absolute)
        if fragment and target == self.page_url:
            return f'#{fragment}'
        return self.link_for(target) + (f'#{fragment}' if fragment else '')

    def _srcset(self, value):
        items = []
        for candidate in value.split(','):
            url, _, descriptor = candidate.strip().partition(' ')
            if not url:
                continue
            absolute = self._absolute(url, allow_data=True)
            if absolute:
                items.append(f'{absolute} {descriptor.strip()}'.strip())
        return ', '.join(items)

    def _css(self, css):
        def url(match):
            absolute = self._absolute(match.group(2), allow_data=True)
            return f'url("{absolute}")' if absolute else 'url("")'

        def imported(match):
            absolute = self._absolute(match.group(2))
            return f'@import "{absolute}"' if absolute else '@import ""'

        return CSS_IMPORT.sub(imported, CSS_URL.sub(url, css))

    def _no_translate(self):
        return self.stack[-1][1] if self.stack else False

    @staticmethod
    def _drop_meta(attrs):
        return 'charset' in attrs or (attrs.get('http-equiv') or '').strip().lower() in DROP_META_EQUIV

    @staticmethod
    def _keep_link(attrs):
        rels = set((attrs.get('rel') or '').lower().split())
        return bool(rels & KEEP_LINK_RELS) and not rels & DROP_LINK_RELS

    def _lazy_images(self, tag, attrs):
        if tag != 'img':
            return attrs
        names = {name for name, _ in attrs}
        values = dict(attrs)
        src = (values.get('src') or '').strip()
        lazy = next((values[name] for name in LAZY_SRC_ATTRS if values.get(name)), None)
        if lazy and (not src or src.lower().startswith('data:')):
            attrs = [(name, value) for name, value in attrs if name != 'src'] + [('src', lazy)]
        if values.get('data-srcset') and 'srcset' not in names:
            attrs = attrs + [('srcset', values['data-srcset'])]
        return attrs

    def _rewrite_attrs(self, tag, attrs, no_translate):
        values = dict(attrs)
        input_type = (values.get('type') or '').lower()
        result = []
        for name, value in self._lazy_images(tag, attrs):
            if name.startswith('on') or name in DROP_ATTRS:
                continue
            if tag == 'html' and name == 'lang' and self.lang:
                continue
            if value is None:
                result.append((name, None))
                continue
            if name in ('href', 'xlink:href'):
                value = self._href(tag, value)
            elif name in RESOURCE_ATTRS:
                value = self._absolute(value, allow_data=name in ('src', 'poster'))
            elif name in ('srcset', 'imagesrcset'):
                value = self._srcset(value)
            elif name == 'style':
                value = self._css(value)
            elif not no_translate and LETTER.search(value) and (
                name in TRANSLATE_ATTRS or (name == 'value' and tag == 'input' and input_type in BUTTON_INPUTS)
            ):
                value = self._slot(value)
            if value is not None:
                result.append((name, value))
        if tag == 'html' and self.lang:
            result.append(('lang', self.lang))
        return result

    def _emit_tag(self, tag, attrs, closed):
        self.out.append(f'<{tag}')
        for name, value in attrs:
            if value is None:
                self.out.append(f' {name}')
            elif isinstance(value, _Slot):
                self.out.extend([f' {name}="', value, '"'])
            else:
                self.out.append(f' {name}="{html.escape(value)}"')
        self.out.append('/>' if closed else '>')

    # -- parser events

    def _start(self, tag, attrs, closed):
        if self.skip:
            if tag == self.skip[0] and not closed:
                self.skip[1] += 1
            return
        if tag in DROP_WITH_CONTENT:
            if not closed:
                self.skip = [tag, 1]
            return
        values = dict(attrs)
        if tag in DROP_VOID:
            href = values.get('href')
            if tag == 'base' and href and not self._base_seen:
                self._base_seen = True
                absolute = self._absolute(href)
                if absolute and urlsplit(absolute).scheme in ('http', 'https'):
                    self.base = absolute
            return
        if tag in UNWRAP:
            return
        if tag == 'meta' and self._drop_meta(values):
            return
        if tag == 'link' and not self._keep_link(values):
            return
        translate_attr = (values.get('translate') or '').strip().lower()
        classes = (values.get('class') or '').split()
        no_translate = (
            tag in NO_TRANSLATE or translate_attr == 'no' or 'notranslate' in classes
            or (self._no_translate() and translate_attr != 'yes')
        )
        self._emit_tag(tag, self._rewrite_attrs(tag, attrs, no_translate), closed)
        if not closed and tag not in VOID:
            self.stack.append((tag, no_translate))
        if tag == 'head' and not self._head_marked:
            self._head_marked = True
            self.out.append(HEAD_MARK)
        elif tag == 'body' and not self._body_marked:
            self._body_marked = True
            self.out.append(BODY_MARK)

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, closed=False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, closed=True)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[0]:
                self.skip[1] -= 1
                if not self.skip[1]:
                    self.skip = None
            return
        if tag in DROP_WITH_CONTENT or tag in DROP_VOID or tag in UNWRAP or tag in VOID:
            return
        for position in range(len(self.stack) - 1, -1, -1):
            if self.stack[position][0] == tag:
                del self.stack[position:]
                break
        self.out.append(f'</{tag}>')

    def handle_data(self, data):
        if self.skip:
            return
        current = self.stack[-1][0] if self.stack else ''
        if current == 'style':
            self.out.append(self._css(data))
        elif self._no_translate() or not LETTER.search(data):
            self.out.append(html.escape(data, quote=False))
        else:
            self.out.append(self._slot(data))

    def handle_decl(self, decl):
        if self._doctype_at is None and decl.lower().startswith('doctype'):
            self._doctype_at = len(self.out)
            self.out.append('<!DOCTYPE html>')

    def unknown_decl(self, data):
        if not self.skip and data.upper().startswith('CDATA['):
            self.out.append(f'<![{data}]>')

    def handle_comment(self, data):
        pass

    def handle_pi(self, data):
        pass

    # -- output

    def render(self, translations=None, head='', body=''):
        parts = []
        for item in self.out:
            if isinstance(item, _Slot):
                text = self.texts[item.index]
                if translations is not None and translations[item.index]:
                    text = translations[item.index]
                parts.append(item.lead + html.escape(text) + item.trail)
            elif item is HEAD_MARK:
                parts.append(head)
            elif item is BODY_MARK:
                parts.append(body)
            else:
                parts.append(item)
        missing = ('' if self._head_marked else head) + ('' if self._body_marked else body)
        if missing:
            parts.insert(0 if self._doctype_at is None else self._doctype_at + 1, missing)
        return ''.join(parts)


# ---------------------------------------------------------------------------- the page


def site_url(url, target, panel=True, original=False):
    params = {'url': url, 'tl': target}
    if panel:
        params['panel'] = '1'
    if original:
        params['view'] = 'original'
    return f"{reverse('polls:translator_website')}?{urlencode(params)}"


def translate_with_budget(texts, target, translate):
    """Translate texts in page order until the character budget is used up."""
    budget = translator_services.max_site_chars()
    chosen, used = [], 0
    for text in texts:
        if used + len(text) > budget:
            break
        chosen.append(text)
        used += len(text)
    translated = list(translate(chosen, target)) if chosen else []
    return translated + [None] * (len(texts) - len(chosen)), len(chosen) < len(texts)


@dataclass
class SiteResult:
    url: str
    html: str = ''
    redirect: bool = False
    source: str = None
    truncated: bool = False
    error: str = ''


def head_html(panel):
    pieces = [
        '<meta charset="utf-8">',
        '<meta name="robots" content="noindex, nofollow">',
        '<meta name="referrer" content="no-referrer">',
    ]
    if panel:
        pieces.append('<style>html{padding-top:52px!important;scroll-padding-top:60px}</style>')
    return ''.join(pieces)


def bar_html(page_url, target, source, original, truncated, error):
    text = BAR_TEXT[target]
    source = source or other_language(target)
    if error:
        note = text['unavailable'].format(error)
    elif not original and source == target:
        note = text['same']
    elif not original and truncated:
        note = text['truncated']
    else:
        note = ''
    return render_to_string('filestore/translator_site_bar.html', {
        'text': text,
        'source_name': text['langs'][source],
        'target_name': text['langs'][target],
        'original': original,
        'note': note,
        'page_url': page_url,
        'translated_url': site_url(page_url, target, panel=True),
        'original_url': site_url(page_url, target, panel=True, original=True),
        'hide_url': site_url(page_url, target, panel=False, original=original),
        'home_url': f"{reverse('polls:translator')}?tab=website",
    })


def render_site(url, target, panel=True, original=False, translate=None):
    """Fetch ``url`` and return its translated (or original) HTML, ready to serve."""
    if target not in LANGUAGES:
        raise SiteError('Choose English or Russian as the target language.', 400)
    page = fetch(url, target)
    if not page.is_html:
        return SiteResult(page.url, redirect=True)
    rewriter = PageRewriter(
        page.url,
        link_for=lambda link: site_url(link, target, panel=panel, original=original),
        lang=None if original else target,
    )
    rewriter.feed(decode_page(page.body, page.content_type))
    rewriter.close()
    result = SiteResult(page.url, source=detect_language(' '.join(rewriter.texts)[:20_000]))
    translations = None
    if not original and rewriter.texts:
        try:
            translations, result.truncated = translate_with_budget(
                rewriter.texts, target, translate or translator_services.translate_texts,
            )
        except translator_services.TranslatorUnavailable as exc:
            result.error = str(exc)
    body = bar_html(page.url, target, result.source, original, result.truncated, result.error) if panel else ''
    result.html = rewriter.render(translations, head=head_html(panel), body=body)
    return result


def protect(response):
    response['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response
