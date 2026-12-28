"""Shared storage for every U9 tool that keeps files for a user.

The file sharing tool is the first consumer (namespace ``fileshare``); the
torrent client and other future tools reuse ``StoredFile`` with their own
namespace, the same per-username folders and the same expiry rules.
"""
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
