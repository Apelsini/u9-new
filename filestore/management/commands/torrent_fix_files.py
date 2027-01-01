from django.core.management.base import BaseCommand

from filestore.models import TorrentJob
from filestore.torrent_services import job_directory, prepare_ready_files
from filestore.transcode import ffmpeg_path


class Command(BaseCommand):
    help = 'Rename finished torrent files to ASCII and show them in Fileshare; report the video converter.'

    def handle(self, *args, **options):
        for job in TorrentJob.objects.filter(status=TorrentJob.READY).select_related('owner'):
            try:
                published = prepare_ready_files(job)
                self.stdout.write(f'job {job.pk}: {published} file(s) added to Fileshare ({job_directory(job)})')
            except (OSError, ValueError) as exc:
                self.stdout.write(f'job {job.pk}: failed - {exc}')
        binary = ffmpeg_path()
        self.stdout.write(f'video converter: {binary or "MISSING - install requirements-torrent.txt"}')
