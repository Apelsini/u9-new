"""Offline English <-> Russian translation.

CTranslate2 runs the Argos Translate 1.9 models (int8, CPU, no PyTorch). Only one direction is
kept in memory at a time: switching costs ~0.3 s and keeps the worker near 450 MB on the shared
host. Sentence splitting is a regex, so the models' Stanza splitters (which need PyTorch) are
never loaded.
"""
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

LANGUAGES = {'en': 'English', 'ru': 'Russian'}


@dataclass(frozen=True)
class ModelPackage:
    direction: str
    url: str
    sha256: str
    size: int
    folder: str


PACKAGES = {
    'en-ru': ModelPackage(
        'en-ru', 'https://argos-net.com/v1/translate-en_ru-1_9.argosmodel',
        '591d743ae103752b88ffc38785c50421320f4eff93c8967e0d3d2e14d4e27811', 195746693, 'translate-en_ru-1_9',
    ),
    'ru-en': ModelPackage(
        'ru-en', 'https://argos-net.com/v1/translate-ru_en-1_9.argosmodel',
        'e9ba8bf722d10a4a4c39f74289d5938fd47eac08dbe4ed0afd22d89445a5c3ac', 156239112, 'translate-ru_en-1_9',
    ),
}

CYRILLIC = re.compile('[А-Яа-яЁё]')
LATIN = re.compile('[A-Za-z]')
LETTER = re.compile(r'[^\W\d_]')
SENTENCE_BREAK = re.compile(r'(?<=[.!?…])(\s+)(?=["«(\[]?[A-ZА-ЯЁ0-9])')
MAX_SENTENCE_CHARS = 600
BATCH_SIZE = 16
CACHE_SIZE = 4000


class EngineUnavailable(RuntimeError):
    pass


def model_dir():
    return Path(getattr(settings, 'TRANSLATOR_MODEL_DIR', Path(settings.BASE_DIR) / 'translator_models'))


def package_dir(direction):
    return model_dir() / PACKAGES[direction].folder


def package_ready(direction):
    folder = package_dir(direction)
    return (folder / 'model' / 'model.bin').is_file() and (folder / 'sentencepiece.model').is_file()


def runtime_version():
    try:
        import ctranslate2
        import sentencepiece  # noqa: F401
    except ImportError:
        return None
    return ctranslate2.__version__


def engine_status():
    models = {direction: package_ready(direction) for direction in PACKAGES}
    runtime = runtime_version()
    return {'runtime': runtime, 'models': models, 'ready': bool(runtime) and all(models.values())}


def detect_language(text):
    """English or Russian by letter script; None when the text has no letters of either."""
    cyrillic = len(CYRILLIC.findall(text))
    latin = len(LATIN.findall(text))
    if not cyrillic and not latin:
        return None
    return 'ru' if cyrillic >= latin else 'en'


def other_language(lang):
    return 'en' if lang == 'ru' else 'ru'


def _split_long(sentence):
    if len(sentence) <= MAX_SENTENCE_CHARS:
        return [sentence]
    parts, current = [], ''
    for piece in re.split(r'(?<=[;,:])\s+', sentence):
        if current and len(current) + len(piece) + 1 > MAX_SENTENCE_CHARS:
            parts.append(current)
            current = piece
        else:
            current = f'{current} {piece}' if current else piece
    if current:
        parts.append(current)
    return parts


def _plan(text, target):
    """Split text into literal pieces and ('direction', sentence) items that need translating.

    Line breaks, indentation and spacing between sentences are kept as literals, so the
    reassembled translation has the same layout as the source.
    """
    plan = []
    for line in re.split(r'(\r\n|\r|\n)', text):
        if line in ('\r\n', '\r', '\n') or not line.strip():
            plan.append(line)
            continue
        stripped = line.strip()
        lead = line[:len(line) - len(line.lstrip())]
        trail = line[len(line.rstrip()):]
        plan.append(lead)
        for index, piece in enumerate(SENTENCE_BREAK.split(stripped)):
            if index % 2:
                plan.append(piece)
                continue
            source = detect_language(piece)
            if source is None or source == target or not LETTER.search(piece):
                plan.append(piece)
                continue
            for number, chunk in enumerate(_split_long(piece)):
                if number:
                    plan.append(' ')
                plan.append((f'{source}-{target}', chunk))
        plan.append(trail)
    return plan


def _match_shape(source, translated):
    """Keep the source's sentence shape: a fragment that starts lowercase or has no final
    punctuation (a formatted run inside a sentence) must not gain a capital or a full stop."""
    if not translated:
        return source
    if source[:1].islower() and translated[:1].isupper():
        translated = translated[:1].lower() + translated[1:]
    if source[-1:] not in '.!?…' and translated.endswith('.') and not translated.endswith('...'):
        translated = translated[:-1]
    return translated


def translate_many(texts, target, translate_sentences, progress=None, should_stop=None):
    """Translate every text into ``target``; text already in ``target`` is left unchanged.

    ``translate_sentences(sentences, direction)`` does the model work, so documents and tests
    can share this layout-preserving logic with a different backend.
    """
    plans = [_plan(text or '', target) for text in texts]
    pending = {}
    for plan in plans:
        for item in plan:
            if isinstance(item, tuple):
                pending.setdefault(item[0], OrderedDict())[item[1]] = None
    total = sum(len(sentences) for sentences in pending.values())
    done = 0
    results = {}
    for direction, sentences in pending.items():
        unique = list(sentences)
        for start in range(0, len(unique), BATCH_SIZE):
            if should_stop and should_stop():
                raise InterruptedError('Translation cancelled')
            chunk = unique[start:start + BATCH_SIZE]
            for source, translated in zip(chunk, translate_sentences(chunk, direction)):
                results[(direction, source)] = _match_shape(source, translated)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    output = []
    for plan in plans:
        output.append(''.join(results[item] if isinstance(item, tuple) else item for item in plan))
    return output


def summarize_languages(text):
    source = detect_language(text or '')
    return source, other_language(source) if source else None


class Engine:
    """Thread-safe model holder used by the worker process."""

    def __init__(self, threads=1, beam_size=2):
        self.threads = max(1, int(threads))
        self.beam_size = beam_size
        self._lock = threading.Lock()
        self._direction = None
        self._translator = None
        self._tokenizer = None
        self._cache = OrderedDict()
        self.last_used = 0.0

    def _load(self, direction):
        if self._direction == direction:
            return
        if not package_ready(direction):
            raise EngineUnavailable(f'The {direction} translation model is not downloaded on the server.')
        try:
            import ctranslate2
            import sentencepiece
        except ImportError as exc:
            raise EngineUnavailable('CTranslate2 or SentencePiece is not installed on the server.') from exc
        self.unload()
        folder = package_dir(direction)
        self._translator = ctranslate2.Translator(
            str(folder / 'model'), device='cpu', compute_type='int8',
            inter_threads=1, intra_threads=self.threads,
        )
        self._tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(folder / 'sentencepiece.model'))
        self._direction = direction

    def unload(self):
        self._translator = None
        self._tokenizer = None
        self._direction = None

    def unload_if_idle(self, idle_seconds):
        if self._direction and time.monotonic() - self.last_used > idle_seconds and self._lock.acquire(blocking=False):
            try:
                self.unload()
                return True
            finally:
                self._lock.release()
        return False

    @property
    def loaded_direction(self):
        return self._direction

    def translate_sentences(self, sentences, direction):
        missing = [s for s in dict.fromkeys(sentences) if (direction, s) not in self._cache]
        if missing:
            with self._lock:
                self._load(direction)
                tokens = [self._tokenizer.encode(s, out_type=str) for s in missing]
                results = self._translator.translate_batch(
                    tokens, beam_size=self.beam_size, max_batch_size=BATCH_SIZE,
                    max_decoding_length=512, max_input_length=512,
                )
                self.last_used = time.monotonic()
            for source, result in zip(missing, results):
                text = self._tokenizer.decode(result.hypotheses[0]).strip() if result.hypotheses else source
                self._cache[(direction, source)] = text or source
                while len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
        else:
            self.last_used = time.monotonic()
        return [self._cache[(direction, s)] for s in sentences]

    def translate(self, texts, target, progress=None, should_stop=None):
        return translate_many(texts, target, self.translate_sentences, progress, should_stop)
