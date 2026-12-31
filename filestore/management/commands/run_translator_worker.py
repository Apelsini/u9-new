from django.core.management.base import BaseCommand, CommandError

from filestore.translator_worker import run_worker


class Command(BaseCommand):
    help = 'Run the single translator worker: live text over a Unix socket plus the document queue.'

    def add_arguments(self, parser):
        parser.add_argument('--poll-seconds', type=float, default=2.0)
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **options):
        poll_seconds = options['poll_seconds']
        if poll_seconds < 0.5 or poll_seconds > 60:
            raise CommandError('--poll-seconds must be between 0.5 and 60.')
        try:
            run_worker(poll_seconds=poll_seconds, once=options['once'], output=self.stdout)
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc
