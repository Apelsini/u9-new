from django.core.management.base import BaseCommand

from filestore.vpn_worker import VpnWorker


class Command(BaseCommand):
    help = 'Run the VPN worker: keeps Xray running with the keys of current customers.'

    def add_arguments(self, parser):
        parser.add_argument('--poll-seconds', type=int, default=None)
        parser.add_argument('--once', action='store_true', help='Apply the current keys once and leave Xray running.')

    def handle(self, *args, **options):
        code = VpnWorker(poll_seconds=options['poll_seconds'], stream=self.stdout).run(once=options['once'])
        if code:
            raise SystemExit(code)
