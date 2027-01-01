from django.core.management.base import BaseCommand

from filestore import vpn_services


class Command(BaseCommand):
    help = 'Create the VPN slot pool and reserve slot N for the user with ID N.'

    def handle(self, *args, **options):
        result = vpn_services.sync_accounts()
        self.stdout.write(
            f"pool {result['pool']} slots (new {result['created']}), "
            f"reserved for users {result['reserved']} (newly linked {result['linked']}), "
            f"active customers {result['active']}"
        )
