from django.apps import AppConfig


class FilestoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'filestore'
    verbose_name = 'File storage'

    def ready(self):
        from . import vpn_signals  # noqa: F401
