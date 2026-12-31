"""Folders, limits and the job queue for the Photo Restore tool.

Every project owns one folder ``FILE_STORAGE_ROOT/<username>/restore/<work_id>/`` holding:

* ``original.<ext>``      - the uploaded file, untouched
* ``thumb.jpg``           - web thumbnail made right after upload
* ``thumb-restored.jpg``  - the processed thumbnail (Preview)
* ``restored.jpg``        - the processed full-size photo (Process)

New settings overwrite the processed files. The folder and its row are removed 48 hours after
upload. A user can keep at most ``PHOTO_RESTORE_MAX_PROJECTS`` projects at once.
"""
import os
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import PhotoProject
from .services import storage_root, ttl, user_folder_name

THUMB_SIZE = 640
KINDS = ('preview', 'full')
ALLOWED_FORMATS = {
    'JPEG': 'jpg',
    'PNG': 'png',
    'WEBP': 'webp',
    'TIFF': 'tif',
    'BMP': 'bmp',
}
FILE_NAMES = {
    'thumb': 'thumb.jpg',
    'thumb_restored': 'thumb-restored.jpg',
    'restored': 'restored.jpg',
}
FILE_LABELS = {
    'original': 'Original photo',
    'thumb': 'Thumbnail',
    'thumb_restored': 'Restored thumbnail',
    'restored': 'Restored photo',
}
DEFAULT_SETTINGS = {
    'colorize': {'enabled': False, 'strength': 100},
    'denoise': {'enabled': True, 'strength': 80, 'mode': 'faithful'},
    'upscale': {'enabled': True, 'scale': 2, 'mode': 'fast'},
}


class PhotoRestoreError(ValueError):
    pass


class ProjectLimitReached(PhotoRestoreError):
    pass


def max_projects():
    return int(getattr(settings, 'PHOTO_RESTORE_MAX_PROJECTS', 20))


def max_upload_bytes():
    return int(getattr(settings, 'PHOTO_RESTORE_MAX_UPLOAD_BYTES', 40 * 1024 * 1024))


def max_input_pixels():
    return int(getattr(settings, 'PHOTO_RESTORE_MAX_INPUT_PIXELS', 16_000_000))


def max_output_pixels():
    return int(getattr(settings, 'PHOTO_RESTORE_MAX_OUTPUT_PIXELS', 36_000_000))


def project_dir(project):
    root = storage_root().resolve()
    folder = (root / user_folder_name(project.owner.username) / 'restore' / project.work_id.hex).resolve()
    if root not in folder.parents:
        raise ValueError('Project folder escapes the storage root')
    return folder


def file_path(project, kind):
    folder = project_dir(project)
    if kind == 'original':
        return folder / f'original.{project.original_ext}'
    return folder / FILE_NAMES[kind]


def download_name(project, kind):
    stem = Path(project.original_name).stem[:80] or 'photo'
    if kind == 'original':
        return f'{stem}.{project.original_ext}'
    suffix = {'thumb': 'thumbnail', 'thumb_restored': 'preview-restored', 'restored': 'restored'}[kind]
    return f'{stem}-{suffix}.jpg'


def active_projects(user, now=None):
    now = now or timezone.now()
    return PhotoProject.objects.filter(owner=user, expires_at__gt=now).order_by('-created_at')


def validate_settings(data):
    """Return a normalised copy of the user's settings or raise PhotoRestoreError."""
    if not isinstance(data, dict):
        raise PhotoRestoreError('Settings must be an object.')

    def section(name):
        value = data.get(name)
        if not isinstance(value, dict):
            raise PhotoRestoreError(f'Missing settings for {name}.')
        return value

    def strength(value):
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise PhotoRestoreError('Strength must be a whole number.') from None
        if not 0 <= number <= 100:
            raise PhotoRestoreError('Strength must be between 0 and 100.')
        return number

    colorize = section('colorize')
    denoise = section('denoise')
    upscale = section('upscale')
    if denoise.get('mode') not in ('faithful', 'strong'):
        raise PhotoRestoreError('Unknown denoise mode.')
    if upscale.get('mode') not in ('fast', 'quality'):
        raise PhotoRestoreError('Unknown upscale model.')
    try:
        scale = int(upscale.get('scale'))
    except (TypeError, ValueError):
        scale = 0
    if scale not in (2, 4):
        raise PhotoRestoreError('Upscale factor must be 2 or 4.')

    normalised = {
        'colorize': {'enabled': colorize.get('enabled') is True, 'strength': strength(colorize.get('strength'))},
        'denoise': {
            'enabled': denoise.get('enabled') is True,
            'strength': strength(denoise.get('strength')),
            'mode': denoise['mode'],
        },
        'upscale': {'enabled': upscale.get('enabled') is True, 'scale': scale, 'mode': upscale['mode']},
    }
    if not any(normalised[key]['enabled'] for key in normalised):
        raise PhotoRestoreError('Turn on at least one function: Colorize, Denoise or Upscale.')
    return normalised


def create_project(user, uploaded):
    if active_projects(user).count() >= max_projects():
        raise ProjectLimitReached(
            f'You already have {max_projects()} photo projects. Delete earlier projects to upload a new photo.'
        )
    if uploaded.size > max_upload_bytes():
        raise PhotoRestoreError(f'The file is larger than {max_upload_bytes() // (1024 * 1024)} MB.')

    try:
        with Image.open(uploaded) as probe:
            image_format = probe.format
            width, height = probe.size
            probe.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise PhotoRestoreError('This file is not a supported image.') from None
    if image_format not in ALLOWED_FORMATS:
        raise PhotoRestoreError('Use a JPEG, PNG, WebP, TIFF or BMP image.')
    if width * height > max_input_pixels():
        raise PhotoRestoreError(
            f'The image is {width}x{height}. The limit is {max_input_pixels() // 1_000_000} megapixels.'
        )

    now = timezone.now()
    project = PhotoProject(
        owner=user,
        work_id=uuid.uuid4(),
        original_name=os.path.basename(uploaded.name or 'photo')[:255] or 'photo',
        original_ext=ALLOWED_FORMATS[image_format],
        original_bytes=uploaded.size,
        created_at=now,
        expires_at=now + ttl(),
    )
    folder = project_dir(project)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        uploaded.seek(0)
        with open(file_path(project, 'original'), 'wb') as handle:
            for chunk in uploaded.chunks():
                handle.write(chunk)
        with Image.open(file_path(project, 'original')) as source:
            image = ImageOps.exif_transpose(source)
            project.width, project.height = image.size
            thumb = image.convert('RGB')
            thumb.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
            thumb.save(file_path(project, 'thumb'), 'JPEG', quality=90)
        project.save()
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return project


def request_run(project, kind, options):
    """Queue (or re-queue) a preview/full job with new settings; newer requests win."""
    if kind not in KINDS:
        raise PhotoRestoreError('Unknown job kind.')
    PhotoProject.objects.filter(pk=project.pk).update(**{
        f'{kind}_status': PhotoProject.QUEUED,
        f'{kind}_settings': options,
        f'{kind}_request': F(f'{kind}_request') + 1,
        f'{kind}_progress': 0,
        f'{kind}_error': '',
        f'{kind}_notes': '',
        f'{kind}_requested_at': timezone.now(),
    })
    project.refresh_from_db()
    return project


def next_job(now=None):
    """Previews run before full-size jobs; each kind is first-in, first-out."""
    now = now or timezone.now()
    for kind in KINDS:
        project = PhotoProject.objects.filter(
            **{f'{kind}_status': PhotoProject.QUEUED}, expires_at__gt=now,
        ).select_related('owner').order_by(f'{kind}_requested_at', 'pk').first()
        if project is not None:
            return project, kind
    return None, None


def claim(project, kind):
    """Mark a queued job running. Returns (request_number, settings) or None if it changed."""
    request_number = getattr(project, f'{kind}_request')
    updated = PhotoProject.objects.filter(
        pk=project.pk, **{f'{kind}_status': PhotoProject.QUEUED, f'{kind}_request': request_number},
    ).update(**{f'{kind}_status': PhotoProject.RUNNING, f'{kind}_progress': 0})
    if not updated:
        return None
    return request_number, getattr(project, f'{kind}_settings')


def _current(project_id, kind, request_number):
    return PhotoProject.objects.filter(pk=project_id, **{f'{kind}_request': request_number})


def report_progress(project_id, kind, request_number, fraction):
    _current(project_id, kind, request_number).filter(
        **{f'{kind}_status': PhotoProject.RUNNING},
    ).update(**{f'{kind}_progress': round(max(0.0, min(1.0, fraction)) * 100, 1)})


def finish(project, kind, request_number, image, notes):
    target = file_path(project, 'thumb_restored' if kind == 'preview' else 'restored')
    temporary = target.with_name(f'.{target.name}.{request_number}.tmp')
    image.save(temporary, 'JPEG', quality=95 if kind == 'full' else 90, subsampling=0)
    with transaction.atomic():
        current = _current(project.pk, kind, request_number).select_for_update().first()
        if current is None:
            temporary.unlink(missing_ok=True)
            return False
        os.replace(temporary, target)
        fields = {
            f'{kind}_status': PhotoProject.DONE,
            f'{kind}_progress': 100,
            f'{kind}_finished_at': timezone.now(),
            f'{kind}_notes': ' '.join(notes)[:500],
        }
        if kind == 'full':
            fields['full_width'], fields['full_height'] = image.size
        _current(project.pk, kind, request_number).update(**fields)
    return True


def fail(project, kind, request_number, message):
    _current(project.pk, kind, request_number).update(**{
        f'{kind}_status': PhotoProject.FAILED,
        f'{kind}_error': str(message)[:500],
        f'{kind}_finished_at': timezone.now(),
    })


def recover_interrupted():
    """Jobs left running by a crashed worker go back to the queue."""
    total = 0
    for kind in KINDS:
        total += PhotoProject.objects.filter(**{f'{kind}_status': PhotoProject.RUNNING}).update(
            **{f'{kind}_status': PhotoProject.QUEUED, f'{kind}_progress': 0},
        )
    return total


def delete_project(project):
    shutil.rmtree(project_dir(project), ignore_errors=True)
    project.delete()


def purge_expired_projects(now=None, user=None):
    now = now or timezone.now()
    expired = PhotoProject.objects.filter(expires_at__lte=now).select_related('owner')
    if user is not None:
        expired = expired.filter(owner=user)
    removed = 0
    for project in expired:
        delete_project(project)
        removed += 1
    return removed


def file_entries(project):
    entries = []
    for kind in ('original', 'thumb', 'thumb_restored', 'restored'):
        path = file_path(project, kind)
        if not path.is_file():
            continue
        stat = path.stat()
        entries.append({
            'kind': kind,
            'label': FILE_LABELS[kind],
            'name': download_name(project, kind),
            'size': stat.st_size,
            'version': int(stat.st_mtime),
        })
    return entries
