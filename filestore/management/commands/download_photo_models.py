import hashlib
import os
import urllib.request

from django.core.management.base import BaseCommand, CommandError

from filestore.photo_engine import MODELS, model_dir


class Command(BaseCommand):
    help = 'Download the pinned ONNX models for Photo Restore and verify their SHA-256 checksums.'

    def handle(self, *args, **options):
        folder = model_dir()
        folder.mkdir(parents=True, exist_ok=True)
        failures = []
        for key, files in MODELS.items():
            for item in files:
                target = folder / item.name
                if target.is_file() and target.stat().st_size == item.size:
                    self.stdout.write(f'{item.name}: already present')
                    continue
                self.stdout.write(f'{item.name}: downloading {item.size / 1e6:.1f} MB ({key})')
                partial = target.with_name(target.name + '.part')
                digest = hashlib.sha256()
                try:
                    with urllib.request.urlopen(item.url, timeout=60) as response, open(partial, 'wb') as handle:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            digest.update(chunk)
                            handle.write(chunk)
                except OSError as exc:
                    partial.unlink(missing_ok=True)
                    failures.append(f'{item.name}: {exc}')
                    continue
                if digest.hexdigest() != item.sha256:
                    partial.unlink(missing_ok=True)
                    failures.append(f'{item.name}: checksum mismatch')
                    continue
                os.replace(partial, target)
                self.stdout.write(f'{item.name}: ok')
        if failures:
            raise CommandError('Some models failed:\n' + '\n'.join(failures))
        self.stdout.write(f'All models are in {folder}')
