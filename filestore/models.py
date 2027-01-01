"""Shared storage for every U9 tool that keeps files for a user.

The file sharing tool is the first consumer (namespace ``fileshare``); the
torrent client and other future tools reuse ``StoredFile`` with their own
namespace, the same per-username folders and the same expiry rules.
"""
import uuid

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class StoredFile(models.Model):
    NAMESPACE_FILESHARE = 'fileshare'

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='stored_files')
    namespace = models.CharField(max_length=32, default=NAMESPACE_FILESHARE, db_index=True)
    original_name = models.CharField(max_length=255)
    stored_name = models.CharField(max_length=500)
    size = models.BigIntegerField(default=0)
    content_type = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    auto_delete = models.BooleanField(default=True)
    downloads_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.original_name} ({self.owner})'

    def is_expired(self, now=None):
        now = now or timezone.now()
        return bool(self.auto_delete and self.expires_at and self.expires_at <= now)

    @property
    def is_image(self):
        return (self.content_type or '').startswith('image/')


class ShareLink(models.Model):
    stored_file = models.OneToOneField(StoredFile, on_delete=models.CASCADE, related_name='share_link')
    token = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f'u9.by/3/{self.token}'


class DownloadLog(models.Model):
    share_link = models.ForeignKey(ShareLink, on_delete=models.CASCADE, related_name='downloads')
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    downloaded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-downloaded_at']

    def __str__(self):
        return f'{self.ip or "unknown IP"} @ {self.downloaded_at:%Y-%m-%d %H:%M}'


class TorrentJob(models.Model):
    QUEUED = 'queued'
    PAUSED = 'paused'
    DOWNLOADING = 'downloading'
    READY = 'ready'
    TRANSFERRING = 'transferring'
    FAILED = 'failed'
    DELETING = 'deleting'

    STATUS_CHOICES = [
        (QUEUED, 'Queued'),
        (PAUSED, 'Paused'),
        (DOWNLOADING, 'Downloading on server'),
        (READY, 'Ready to transfer'),
        (TRANSFERRING, 'Transferring to your device'),
        (FAILED, 'Failed'),
        (DELETING, 'Removing'),
    ]

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='torrent_jobs')
    source_file = models.ForeignKey(
        StoredFile, on_delete=models.PROTECT, related_name='torrent_source_jobs',
    )
    delivery_file = models.ForeignKey(
        StoredFile, on_delete=models.SET_NULL, null=True, blank=True, related_name='torrent_delivery_jobs',
    )
    work_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=255)
    info_hash = models.CharField(max_length=80, blank=True, db_index=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=QUEUED, db_index=True)
    position = models.PositiveIntegerField(default=0)
    download_progress = models.FloatField(default=0)
    transfer_progress = models.FloatField(default=0)
    total_bytes = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    download_rate = models.PositiveBigIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    error_message = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ['position', 'created_at']
        indexes = [
            models.Index(fields=['status', 'created_at'], name='torrent_status_created'),
            models.Index(fields=['owner', 'status', 'position'], name='torrent_owner_queue'),
        ]

    def __str__(self):
        return f'{self.name} ({self.get_status_display()})'


class TorrentDevice(models.Model):
    """The customer's Android sync app: when it is online, finished torrents wait for it."""

    owner = models.OneToOneField(User, on_delete=models.CASCADE, related_name='torrent_device')
    last_seen_at = models.DateTimeField(null=True, blank=True, db_index=True)
    user_agent = models.CharField(max_length=255, blank=True)
    delivered_count = models.PositiveIntegerField(default=0)
    delivered_bytes = models.PositiveBigIntegerField(default=0)

    def __str__(self):
        return f'Torrent device of {self.owner}'


class PhotoProject(models.Model):
    """One uploaded photo and its restored versions, kept together in one folder.

    The preview (web thumbnail) and the full-size result are two independent jobs. Each new
    request bumps its ``*_request`` counter, so a worker that finishes an outdated request
    never overwrites the newer one.
    """
    IDLE = 'idle'
    QUEUED = 'queued'
    RUNNING = 'running'
    DONE = 'done'
    FAILED = 'failed'
    STATUS_CHOICES = [
        (IDLE, 'Not started'),
        (QUEUED, 'Queued'),
        (RUNNING, 'Processing'),
        (DONE, 'Done'),
        (FAILED, 'Failed'),
    ]

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='photo_projects')
    work_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    original_name = models.CharField(max_length=255)
    original_ext = models.CharField(max_length=8)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    original_bytes = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(db_index=True)

    preview_status = models.CharField(max_length=8, choices=STATUS_CHOICES, default=IDLE, db_index=True)
    preview_settings = models.JSONField(default=dict, blank=True)
    preview_request = models.PositiveIntegerField(default=0)
    preview_progress = models.FloatField(default=0)
    preview_error = models.CharField(max_length=500, blank=True)
    preview_requested_at = models.DateTimeField(null=True, blank=True)
    preview_finished_at = models.DateTimeField(null=True, blank=True)
    preview_notes = models.CharField(max_length=500, blank=True)

    full_status = models.CharField(max_length=8, choices=STATUS_CHOICES, default=IDLE, db_index=True)
    full_settings = models.JSONField(default=dict, blank=True)
    full_request = models.PositiveIntegerField(default=0)
    full_progress = models.FloatField(default=0)
    full_error = models.CharField(max_length=500, blank=True)
    full_requested_at = models.DateTimeField(null=True, blank=True)
    full_finished_at = models.DateTimeField(null=True, blank=True)
    full_notes = models.CharField(max_length=500, blank=True)
    full_width = models.PositiveIntegerField(default=0)
    full_height = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.original_name} ({self.owner})'


class TranslationJob(models.Model):
    """One uploaded document translated by the translator worker into the user's Fileshare."""

    QUEUED = 'queued'
    RUNNING = 'running'
    DONE = 'done'
    FAILED = 'failed'
    STATUS_CHOICES = [
        (QUEUED, 'Waiting'),
        (RUNNING, 'Translating'),
        (DONE, 'Done'),
        (FAILED, 'Failed'),
    ]
    LANGUAGE_CHOICES = [('en', 'English'), ('ru', 'Russian')]

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='translation_jobs')
    original_name = models.CharField(max_length=255)
    target_lang = models.CharField(max_length=2, choices=LANGUAGE_CHOICES)
    source_file = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.SET_NULL, related_name='translation_source_jobs',
    )
    result_file = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.SET_NULL, related_name='translation_result_jobs',
    )
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default=QUEUED, db_index=True)
    progress = models.FloatField(default=0)
    error = models.CharField(max_length=500, blank=True)
    segments = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.original_name} -> {self.target_lang} ({self.owner})'

    @property
    def is_busy(self):
        return self.status in (self.QUEUED, self.RUNNING)


def _vpn_feed_token():
    import secrets
    return secrets.token_urlsafe(32)


class VpnAccount(models.Model):
    """One VPN tunnel key. Slot N is reserved for the user with ID N; only customers can connect."""

    slot = models.PositiveIntegerField(primary_key=True)
    user = models.OneToOneField(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='vpn_account',
    )
    key = models.UUIDField(default=uuid.uuid4, unique=True)
    feed_token = models.CharField(max_length=64, unique=True, default=_vpn_feed_token)
    created_at = models.DateTimeField(default=timezone.now)
    rotated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['slot']

    def __str__(self):
        return f'VPN slot {self.slot} ({self.user or "free"})'
