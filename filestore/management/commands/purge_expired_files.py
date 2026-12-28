from django.core.management.base import BaseCommand

from filestore.services import purge_expired_files


class Command(BaseCommand):
    help = 'Delete stored files whose automatic deletion timer has passed.'

    def handle(self, *args, **options):
        removed = purge_expired_files()
        self.stdout.write(f'Removed {removed} expired file(s).')
