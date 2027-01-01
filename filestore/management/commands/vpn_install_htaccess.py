import re
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

BEGIN = '# BEGIN U9 VPN'
END = '# END U9 VPN'


def vpn_block():
    path = settings.VPN_PATH.lstrip('/')
    return '\n'.join([
        BEGIN,
        '# Forwards the VPN tunnel path to the local Xray worker (see DEPLOY_CPANEL.md).',
        '<IfModule mod_setenvif.c>',
        f'    SetEnvIf Request_URI "^/{re.escape(path)}" no-gzip=1 dont-vary=1',
        '</IfModule>',
        '<IfModule mod_rewrite.c>',
        '    RewriteEngine On',
        f'    RewriteRule ^{re.escape(path)}(/.*)?$ http://127.0.0.1:{settings.VPN_LOCAL_PORT}/{path}$1 [P,L]',
        '</IfModule>',
        END,
    ])


class Command(BaseCommand):
    help = 'Add (or with --remove, delete) the VPN proxy rule at the top of public_html/.htaccess.'

    def add_arguments(self, parser):
        parser.add_argument('--file', default=str(Path(settings.PUBLIC_HTML) / '.htaccess'))
        parser.add_argument('--remove', action='store_true')

    def handle(self, *args, **options):
        target = Path(options['file'])
        current = target.read_text() if target.exists() else ''
        cleaned = re.sub(rf'{re.escape(BEGIN)}.*?{re.escape(END)}\n*', '', current, flags=re.S)
        updated = cleaned if options['remove'] else vpn_block() + '\n\n' + cleaned
        if updated == current:
            self.stdout.write(f'{target} is already up to date.')
            return
        if target.exists():
            shutil.copy2(target, target.with_name('.htaccess.before-vpn'))
        target.write_text(updated)
        self.stdout.write(f'{"Removed the VPN rule from" if options["remove"] else "Added the VPN rule to"} {target}')
