from django.contrib import admin

from .models import DownloadLog, ShareLink, StoredFile


@admin.register(StoredFile)
class StoredFileAdmin(admin.ModelAdmin):
    list_display = ('original_name', 'owner', 'namespace', 'size', 'created_at', 'expires_at', 'auto_delete', 'downloads_count')
    list_filter = ('namespace', 'auto_delete', 'created_at')
    search_fields = ('original_name', 'owner__username')
    readonly_fields = ('downloads_count',)


@admin.register(ShareLink)
class ShareLinkAdmin(admin.ModelAdmin):
    list_display = ('token', 'stored_file', 'created_at')
    search_fields = ('token', 'stored_file__original_name')


@admin.register(DownloadLog)
class DownloadLogAdmin(admin.ModelAdmin):
    list_display = ('share_link', 'ip', 'downloaded_at')
    list_filter = ('downloaded_at',)
    search_fields = ('ip', 'share_link__token')
