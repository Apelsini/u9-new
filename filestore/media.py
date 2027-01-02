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
# Formats every current browser decodes directly; the rest (AVI, MKV, WMV, …) are converted.
NATIVE_EXTENSIONS = {
    '.m4v', '.mov', '.mp4', '.ogv', '.webm',
    '.aac', '.flac', '.m4a', '.m4b', '.mp3', '.oga', '.ogg', '.opus', '.wav', '.weba',
}
_FALLBACK_TYPES = {
    '.avi': 'video/x-msvideo', '.mkv': 'video/x-matroska', '.ts': 'video/mp2t',
    '.wmv': 'video/x-ms-wmv', '.3gp': 'video/3gpp', '.mka': 'audio/x-matroska',
    '.wma': 'audio/x-ms-wma', '.flac': 'audio/flac', '.opus': 'audio/ogg',
    '.weba': 'audio/webm', '.m4b': 'audio/mp4', '.alac': 'audio/mp4',
}
_RANGE_PATTERN = re.compile(r'^bytes=(\d*)-(\d*)$')
CHUNK_SIZE = 256 * 1024


def media_details(filename):
    """Describe a known audio/video file: MIME type, kind and whether browsers play it natively."""
    suffix = (filename.rsplit('/', 1)[-1].rsplit('.', 1)[-1] if '.' in filename else '').lower()
    extension = f'.{suffix}'
    if extension not in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS:
        return None
    content_type = _FALLBACK_TYPES.get(extension) or mimetypes.guess_type(filename)[0] or ''
    if not content_type.startswith(('audio/', 'video/')):
        content_type = 'video/mp4' if extension in VIDEO_EXTENSIONS else 'audio/mpeg'
    kind = 'video' if extension in VIDEO_EXTENSIONS else 'audio'
    return {'content_type': content_type, 'kind': kind, 'native': extension in NATIVE_EXTENSIONS}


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
    return _ranged_response(request, opener, size, content_type, filename, as_attachment=False)


def download_response(request, path, filename, content_type='application/octet-stream'):
    """Stream a file as a resumable download (HTTP ranges) instead of one huge response body."""
    response = _ranged_response(
        request, lambda: path.open('rb'), path.stat().st_size, content_type, filename,
        as_attachment=True,
    )
    del response['Content-Security-Policy']
    return response


def _ranged_response(request, opener, size, content_type, filename, as_attachment):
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
    response['Content-Disposition'] = content_disposition_header(as_attachment, filename)
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Frame-Options'] = 'SAMEORIGIN'
    response['Cache-Control'] = 'private, no-store'
    response['Content-Security-Policy'] = "default-src 'none'; media-src 'self'; frame-ancestors 'self'; sandbox"
    return response
