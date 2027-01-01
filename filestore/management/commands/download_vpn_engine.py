import hashlib
import io
import os
import subprocess
import urllib.request
import zipfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from filestore import vpn_services

RELEASE_URL = 'https://github.com/XTLS/Xray-core/releases/download/{version}/{asset}'
USER_AGENT = 'U9-Toolkit/1.0 (+https://u9.by)'


def _fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


class Command(BaseCommand):
    help = 'Download the Xray-core binary used by the VPN worker (no root needed).'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true')

    def handle(self, *args, **options):
        version = settings.VPN_XRAY_VERSION
        target = vpn_services.xray_path()
        if target.exists() and not options['force']:
            current = subprocess.run([str(target), 'version'], capture_output=True, text=True).stdout
            if version.lstrip('v') in current:
                self.stdout.write(f'Xray {version} is already installed at {target}')
                return
        asset = vpn_services.xray_asset_name()
        url = RELEASE_URL.format(version=version, asset=asset)
        self.stdout.write(f'Downloading {url}')
        try:
            archive = _fetch(url)
            digest_text = _fetch(url + '.dgst').decode('utf-8', 'replace')
        except OSError as error:
            raise CommandError(f'Download failed: {error}')
        actual = hashlib.sha256(archive).hexdigest()
        if actual not in digest_text.lower():
            raise CommandError('Checksum mismatch; the download was not installed.')
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            data = bundle.read('xray')
        temporary = target.with_suffix('.new')
        temporary.write_bytes(data)
        os.chmod(temporary, 0o755)
        os.replace(temporary, target)
        version_line = subprocess.run([str(target), 'version'], capture_output=True, text=True).stdout.splitlines()
        self.stdout.write(f'Installed {version_line[0] if version_line else target}')
