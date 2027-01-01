from django.contrib import admin, messages

from . import vpn_services
from .models import DownloadLog, ShareLink, StoredFile, VpnAccount


class VpnStateFilter(admin.SimpleListFilter):
    title = 'VPN access'
    parameter_name = 'state'

    def lookups(self, request, model_admin):
        return (
            ('active', 'Can connect (customer)'),
            ('blocked', 'Reserved, no customer'),
            ('free', 'Free slot'),
        )

    def queryset(self, request, queryset):
        value = self.value()
        if value == 'active':
            return queryset.filter(user__is_active=True, user__is_staff=True)
        if value == 'blocked':
            return queryset.filter(user__isnull=False).exclude(user__is_active=True, user__is_staff=True)
        if value == 'free':
            return queryset.filter(user__isnull=True)
        return queryset


@admin.register(VpnAccount)
class VpnAccountAdmin(admin.ModelAdmin):
    list_display = ('slot', 'user', 'can_connect', 'masked_key', 'created_at', 'rotated_at')
    list_display_links = ('slot',)
    list_filter = (VpnStateFilter, 'rotated_at')
    search_fields = ('user__username', 'user__email', '=slot', 'key')
    list_select_related = ('user',)
    list_per_page = 100
    readonly_fields = ('slot', 'user', 'can_connect', 'key', 'feed_token', 'created_at', 'rotated_at', 'client_link')
    fields = readonly_fields
    actions = ('replace_keys',)

    @admin.display(boolean=True, description='Can connect')
    def can_connect(self, obj):
        return vpn_services.can_use_vpn(obj.user)

    @admin.display(description='Key')
    def masked_key(self, obj):
        key = str(obj.key)
        return f'{key[:8]}…{key[-4:]}'

    @admin.display(description='Connection link')
    def client_link(self, obj):
        return vpn_services.client_link(obj)

    @admin.action(description='Replace key (old devices lose access)')
    def replace_keys(self, request, queryset):
        count = 0
        for account in queryset:
            vpn_services.rotate(account)
            count += 1
        self.message_user(request, f'Replaced {count} VPN key(s). The worker picks them up within a minute.', messages.SUCCESS)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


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
