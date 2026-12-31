"""Storage operations shared by U9 tools.

Files live outside the public web root under ``FILE_STORAGE_ROOT/<username>/``
and are only ever served through a view, so the short link is the single way
in. Each stored file carries its own expiry: 48 hours by default, or nothing
when the owner switches automatic deletion off.
"""
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.db import IntegrityError
from django.db.models import F
from django.utils import timezone
from django.utils.text import get_valid_filename

from .models import DownloadLog, ShareLink, StoredFile, TorrentJob

TOKEN_ALPHABET = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
TOKEN_LENGTH = 11


def ttl():
    return timedelta(hours=getattr(settings, 'FILESHARE_TTL_HOURS', 48))


def storage_root():
    return Path(getattr(settings, 'FILE_STORAGE_ROOT', Path(settings.BASE_DIR) / 'file_storage'))


def user_folder_name(username):
    safe = re.sub(r'[^A-Za-z0-9._-]+', '_', str(username)).strip('._')
    return safe or 'user'


def stored_file_path(stored):
    root = storage_root().resolve()
    path = (root / stored.stored_name).resolve()
    if root not in path.parents:
        raise ValueError('Stored file escapes the storage root')
    return path


def save_upload(user, uploaded_file, namespace=StoredFile.NAMESPACE_FILESHARE):
    original = os.path.basename(uploaded_file.name or 'file')[:255] or 'file'
    # Passenger on cPanel may run Python with an ASCII filesystem encoding, where a
    # non-ASCII path raises UnicodeEncodeError. The original name stays in the DB.
    ascii_name = original.encode('ascii', 'ignore').decode('ascii')
    try:
        safe_name = get_valid_filename(ascii_name)[:120] if ascii_name.strip(' .') else ''
    except SuspiciousFileOperation:
        safe_name = ''
    safe_name = safe_name or 'file'
    suffix = re.sub(r'[^A-Za-z0-9.]', '', Path(original).suffix)[:16]
    if suffix == '.':
        suffix = ''
    stem = Path(safe_name).stem.strip('._')[:80] or 'file'

    folder_name = user_folder_name(user.username)
    folder = storage_root() / folder_name
    folder.mkdir(parents=True, exist_ok=True)

    disk_name = f'{uuid.uuid4().hex[:12]}-{stem}{suffix}'
    stored_name = f'{folder_name}/{disk_name}'
    destination = folder / disk_name

    try:
        with open(destination, 'wb') as handle:
            for chunk in uploaded_file.chunks():
                handle.write(chunk)
        size = destination.stat().st_size
        now = timezone.now()
        return StoredFile.objects.create(
            owner=user,
            namespace=namespace,
            original_name=original,
            stored_name=stored_name,
            size=size,
            content_type=(getattr(uploaded_file, 'content_type', '') or '')[:128],
            created_at=now,
            auto_delete=True,
            expires_at=now + ttl(),
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def delete_stored_file(stored):
    try:
        stored_file_path(stored).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    stored.delete()


def purge_expired_files(now=None):
    now = now or timezone.now()
    expired = StoredFile.objects.filter(auto_delete=True, expires_at__isnull=False, expires_at__lte=now)
    removed = 0
    for stored in expired.iterator():
        job = TorrentJob.objects.filter(delivery_file=stored).first()
        if job is not None:
            from .torrent_services import delete_torrent_job

            delete_torrent_job(job)
        else:
            delete_stored_file(stored)
        removed += 1
    from .torrent_services import purge_expired_jobs

    return removed + purge_expired_jobs(now)


def set_auto_delete(stored, enabled):
    stored.auto_delete = bool(enabled)
    stored.expires_at = timezone.now() + ttl() if enabled else None
    stored.save(update_fields=['auto_delete', 'expires_at'])
    return stored


def _base62(number, length):
    chars = []
    base = len(TOKEN_ALPHABET)
    while number:
        number, remainder = divmod(number, base)
        chars.append(TOKEN_ALPHABET[remainder])
    text = ''.join(reversed(chars))[-length:]
    return text.rjust(length, TOKEN_ALPHABET[0])


def make_token(user_id, when=None, nonce=None):
    """Short hash mixing the user id, the upload datetime and a random nonce."""
    when = when or timezone.now()
    nonce = nonce or secrets.token_hex(8)
    payload = f'{user_id}:{int(when.timestamp() * 1000)}:{nonce}'.encode('utf-8')
    digest = hmac.new(settings.SECRET_KEY.encode('utf-8'), payload, hashlib.sha256).digest()
    return _base62(int.from_bytes(digest[:8], 'big'), TOKEN_LENGTH)


def create_share_link(stored_file, when=None):
    when = when or stored_file.created_at or timezone.now()
    for _ in range(10):
        token = make_token(stored_file.owner_id, when)
        if ShareLink.objects.filter(token=token).exists():
            continue
        try:
            return ShareLink.objects.create(stored_file=stored_file, token=token)
        except IntegrityError:
            continue
    raise RuntimeError('Could not allocate a unique share token')


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    candidate = forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR', '')
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def record_download(share_link, ip=None, user_agent=''):
    DownloadLog.objects.create(share_link=share_link, ip=ip, user_agent=(user_agent or '')[:255])
    StoredFile.objects.filter(pk=share_link.stored_file_id).update(downloads_count=F('downloads_count') + 1)
