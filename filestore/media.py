"""Safe media-type detection and byte-range streaming for private downloads."""
import mimetypes
import re

from django.http import HttpResponse, StreamingHttpResponse
from django.utils.http import content_disposition_header

VIDEO_EXTENSIONS = {
    '.3gp', '.avi', '.m4v', '.mkv', '.mov', '.mp4', '.mpeg', '.mpg', '.ogv',
    '.ts', '.webm', '.wmv',
}
AUDIO_EXTENSIONS = {
    '.aac', '.aif', '.aiff', '.alac', '.flac', '.m4a', '.m4b', '.mid',
    '.midi', '.mka', '.mp3', '.oga', '.ogg', '.opus', '.wav', '.weba', '.wma',
}
_RANGE_PATTERN = re.compile(r'^bytes=(\d*)-(\d*)$')
CHUNK_SIZE = 256 * 1024


def media_details(filename):
    """Return a browser-playable MIME type only for known audio/video extensions."""
    suffix = (filename.rsplit('/', 1)[-1].rsplit('.', 1)[-1] if '.' in filename else '').lower()
    extension = f'.{suffix}'
    if extension not in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS:
        return None
    content_type = mimetypes.guess_type(filename)[0] or ''
    if not content_type.startswith(('audio/', 'video/')):
        return None
    return {'content_type': content_type, 'kind': content_type.split('/', 1)[0]}


def _byte_range(request, size):
    header = request.headers.get('Range', '')
    if not header:
        return 200, 0, max(0, size - 1)
    match = _RANGE_PATTERN.fullmatch(header.strip())
    if not match or size <= 0:
        return 416, 0, 0
    first, last = match.groups()
    if not first:
        suffix_length = int(last or 0)
        if suffix_length <= 0:
            return 416, 0, 0
        start = max(0, size - suffix_length)
        end = size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
        if start >= size or end < start:
            return 416, 0, 0
    return 206, start, end


def _stream(opener, start, length):
    with opener() as handle:
        handle.seek(start)
        remaining = length
        while remaining:
            chunk = handle.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def media_response(request, opener, size, content_type, filename):
    status, start, end = _byte_range(request, size)
    if status == 416:
        response = HttpResponse(status=416)
        response['Content-Range'] = f'bytes */{size}'
    else:
        length = max(0, end - start + 1)
        if request.method == 'HEAD':
            response = HttpResponse(status=status)
        else:
            response = StreamingHttpResponse(
                _stream(opener, start, length),
                status=status,
                content_type=content_type,
            )
        response['Content-Length'] = str(length)
        response['Accept-Ranges'] = 'bytes'
        if status == 206:
            response['Content-Range'] = f'bytes {start}-{end}/{size}'
    response['Content-Disposition'] = content_disposition_header(False, filename)
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Frame-Options'] = 'SAMEORIGIN'
    response['Cache-Control'] = 'private, no-store'
    response['Content-Security-Policy'] = "default-src 'none'; media-src 'self'; frame-ancestors 'self'; sandbox"
    return response
