import hashlib
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from filestore.translator_engine import PACKAGES, model_dir, package_dir, package_ready

# Only the CTranslate2 model and the tokenizer are needed; the bundled Stanza splitter needs PyTorch.
KEEP = ('sentencepiece.model', 'metadata.json', 'README.md', 'model/')


class Command(BaseCommand):
    help = 'Download and verify the Argos Translate 1.9 English<->Russian models.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='Download again even when the model is present.')

    def handle(self, *args, **options):
        root = model_dir()
        root.mkdir(parents=True, exist_ok=True)
        for direction, package in PACKAGES.items():
            if package_ready(direction) and not options['force']:
                self.stdout.write(f'{direction}: already installed in {package_dir(direction)}')
                continue
            self.stdout.write(f'{direction}: downloading {package.size / 1024 / 1024:.0f} MB from {package.url}')
            with tempfile.TemporaryDirectory(dir=root) as temp:
                archive_path = Path(temp) / 'model.zip'
                digest = hashlib.sha256()
                try:
                    # The model host rejects Python's default "Python-urllib" User-Agent with 403.
                    request = urllib.request.Request(package.url, headers={'User-Agent': 'u9-translator/1.0'})
                    with urllib.request.urlopen(request, timeout=60) as response, open(archive_path, 'wb') as handle:
                        while chunk := response.read(1024 * 1024):
                            digest.update(chunk)
                            handle.write(chunk)
                except OSError as exc:
                    raise CommandError(f'{direction}: download failed: {exc}') from exc
                if digest.hexdigest() != package.sha256:
                    raise CommandError(f'{direction}: checksum mismatch, the download is damaged. Run the command again.')
                staging = Path(temp) / 'unpacked'
                with zipfile.ZipFile(archive_path) as archive:
                    for member in archive.infolist():
                        relative = member.filename.split('/', 1)[1] if '/' in member.filename else ''
                        if member.is_dir() or not relative.startswith(KEEP) or '..' in Path(relative).parts:
                            continue
                        destination = staging / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(member) as source, open(destination, 'wb') as target:
                            shutil.copyfileobj(source, target)
                final = package_dir(direction)
                shutil.rmtree(final, ignore_errors=True)
                staging.replace(final)
            if not package_ready(direction):
                raise CommandError(f'{direction}: the archive did not contain the expected model files.')
            self.stdout.write(self.style.SUCCESS(f'{direction}: installed in {final}'))
