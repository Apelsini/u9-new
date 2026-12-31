import resource
import sys
import time

import numpy as np
from django.core.management.base import BaseCommand

from filestore import photo_engine, photo_worker


class Command(BaseCommand):
    help = 'Check the Photo Restore engine: runtime, models, worker heartbeat and a test inference per model.'

    def add_arguments(self, parser):
        parser.add_argument('--skip-inference', action='store_true')

    def say(self, message):
        self.stdout.write(message)
        self.stdout.flush()
        sys.stdout.flush()

    def handle(self, *args, **options):
        say = self.say
        say(f'python        {sys.version.split()[0]}')
        say(f'onnxruntime   {photo_engine.runtime_version() or "NOT INSTALLED (pip install -r requirements-photo.txt)"}')
        say(f'threads       {photo_engine.thread_count()}')
        say(f'model folder  {photo_engine.model_dir()}')
        soft, _ = resource.getrlimit(resource.RLIMIT_AS)
        say(f'address limit {"unlimited" if soft == resource.RLIM_INFINITY else f"{soft / 1048576:.0f} MB"}')
        say(f'worker alive  {"yes" if photo_worker.worker_alive() else "NO (heartbeat missing or older than 60s)"}')
        for key in photo_engine.MODELS:
            say(f'model {key:17} {"ok" if photo_engine.model_ready(key) else "MISSING (manage.py download_photo_models)"}')
        if options['skip_inference'] or not photo_engine.runtime_available():
            return

        tests = {
            'colorize': (1, 3, photo_engine.COLORIZE_SIZE, photo_engine.COLORIZE_SIZE),
            'denoise_faithful': (1, 3, 128, 128),
            'denoise_strong': (1, 3, 128, 128),
            'upscale_fast': (1, 3, 64, 64),
            'upscale_quality': (1, 3, 64, 64),
        }
        for key, shape in tests.items():
            if not photo_engine.model_ready(key):
                continue
            say(f'test {key}: loading ...')
            started = time.monotonic()
            try:
                session = photo_engine._session(key)
                loaded = time.monotonic() - started
                name = session.get_inputs()[0].name
                session.run(None, {name: np.random.rand(*shape).astype(np.float32)})
            except Exception as exc:  # noqa: BLE001 - report every model
                say(f'test {key}: FAILED {exc}')
                continue
            finally:
                photo_engine.release_sessions()
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
            say(f'test {key}: ok, load {loaded:.1f}s, run {time.monotonic() - started - loaded:.1f}s, '
                f'peak memory {peak:.0f} MB')
        say('All checks finished. If the command printed "Killed", the hosting memory limit is too low.')
