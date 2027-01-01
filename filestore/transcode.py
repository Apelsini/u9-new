"""On-the-fly conversion of formats browsers cannot decode (AVI, MKV, WMV, …) to streamable MP4.

ffmpeg is looked up in FFMPEG_BINARY, then PATH, then the static build shipped by the
optional ``imageio-ffmpeg`` package, so it works on cPanel hosts without system packages.
"""
import fcntl
import os
import re
import shutil
import subprocess
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse, StreamingHttpResponse

from . import services

MAX_PARALLEL_CONVERSIONS = 2
READ_SIZE = 64 * 1024
_DURATION_PATTERN = re.compile(r'Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)')


def ffmpeg_path():
    configured = getattr(settings, 'FFMPEG_BINARY', '') or os.environ.get('FFMPEG_BINARY', '')
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which('ffmpeg')
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def probe_duration(path):
    binary = ffmpeg_path()
    if not binary:
        return None
    try:
        result = subprocess.run(
            [binary, '-hide_banner', '-nostdin', '-i', str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = _DURATION_PATTERN.search(result.stderr.decode('utf-8', 'replace'))
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _acquire_slot():
    root = services.storage_root().resolve()
    root.mkdir(parents=True, exist_ok=True)
    for index in range(MAX_PARALLEL_CONVERSIONS):
        handle = (root / f'.transcode-slot-{index}.lock').open('a+')
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            handle.close()
    return None


def _lower_priority():
    try:
        os.nice(10)
    except OSError:
        pass


class _ConversionStream:
    """Iterator over ffmpeg output that always stops the process and frees its slot on close."""

    def __init__(self, process, slot):
        self.process = process
        self.slot = slot
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        chunk = self.process.stdout.read(READ_SIZE)
        if not chunk:
            self.close()
            raise StopIteration
        return chunk

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.process.poll() is None:
                self.process.kill()
            self.process.stdout.close()
            self.process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            self.slot.close()


def conversion_response(request, path, kind, start_seconds=0.0):
    if request.method == 'HEAD':
        response = HttpResponse(content_type='video/mp4' if kind == 'video' else 'audio/mp4')
        response['Cache-Control'] = 'private, no-store'
        return response
    binary = ffmpeg_path()
    if not binary:
        return HttpResponse('Server-side conversion is not installed.', status=503, content_type='text/plain')
    slot = _acquire_slot()
    if slot is None:
        response = HttpResponse('Too many conversions are running. Try again shortly.', status=429, content_type='text/plain')
        response['Retry-After'] = '15'
        return response

    args = [binary, '-hide_banner', '-loglevel', 'error', '-nostdin']
    if start_seconds > 0:
        args += ['-ss', f'{start_seconds:.3f}']
    args += ['-i', str(path)]
    if kind == 'video':
        args += [
            '-map', '0:v:0', '-map', '0:a:0?',
            # ultrafast keeps real-time playback possible on a CPU-limited shared host.
            '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-crf', '25',
            '-pix_fmt', 'yuv420p', '-vf', "scale='min(1280,iw)':-2",
            '-c:a', 'aac', '-b:a', '160k', '-ac', '2',
            '-threads', '2',
        ]
        content_type = 'video/mp4'
    else:
        args += ['-map', '0:a:0', '-vn', '-c:a', 'aac', '-b:a', '192k', '-ac', '2']
        content_type = 'audio/mp4'
    args += ['-movflags', 'frag_keyframe+empty_moov+default_base_moof', '-f', 'mp4', 'pipe:1']

    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            preexec_fn=_lower_priority,
        )
    except OSError:
        slot.close()
        return HttpResponse('Could not start the converter.', status=503, content_type='text/plain')

    response = StreamingHttpResponse(_ConversionStream(process, slot), content_type=content_type)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; media-src 'self'; frame-ancestors 'self'; sandbox"
    return response


def parse_start(request):
    try:
        value = float(request.GET.get('start', '0'))
    except ValueError:
        return 0.0
    if value != value or value < 0:
        return 0.0
    return min(value, 7 * 24 * 3600)
