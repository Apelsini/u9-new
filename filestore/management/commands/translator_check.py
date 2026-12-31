import resource
import time

from django.core.management.base import BaseCommand

from filestore import translator_services
from filestore.translator_engine import Engine, EngineUnavailable, engine_status, model_dir
from filestore.translator_worker import worker_alive

SAMPLES = {
    'ru': 'The quarterly report shows a steady increase in revenue.',
    'en': 'Квартальный отчёт показывает устойчивый рост выручки.',
}


class Command(BaseCommand):
    help = 'Check the translator installation, the models and the running worker.'

    def handle(self, *args, **options):
        status = engine_status()
        self.stdout.write(f'ctranslate2   {status["runtime"] or "MISSING"}')
        self.stdout.write(f'model folder  {model_dir()}')
        for direction, ready in status['models'].items():
            self.stdout.write(f'model {direction}   {"ok" if ready else "MISSING (run download_translator_models)"}')
        alive = worker_alive()
        self.stdout.write(f'worker alive  {"yes" if alive else "no"}')
        engine = Engine()
        for target, text in SAMPLES.items():
            started = time.monotonic()
            try:
                result = engine.translate([text], target)[0]
            except EngineUnavailable as exc:
                self.stdout.write(self.style.ERROR(f'test -> {target}: {exc}'))
                continue
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
            self.stdout.write(f'test -> {target}: {result!r} ({time.monotonic() - started:.1f}s, peak {peak} MB)')
        if alive:
            try:
                answer = translator_services.translate_text('Hello, world', 'ru')
                self.stdout.write(f'worker socket {answer["translation"]!r}')
            except translator_services.TranslatorUnavailable as exc:
                self.stdout.write(self.style.ERROR(f'worker socket {exc}'))
