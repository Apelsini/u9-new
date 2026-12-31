"""Local ONNX inference for the Photo Restore tool.

Three stages run in a fixed order, each optional:

1. Colorize  - DDColor-T (piddnad/DDColor, Apache-2.0). Predicts the Lab a/b channels for a
   512x512 grey image; they are upscaled and merged with the full-resolution lightness.
2. Denoise   - SCUNet real-world blind denoiser (cszn/SCUNet, Apache-2.0). Removes film grain,
   sensor noise, JPEG blocks and offset-print/scan texture.
3. Upscale   - Real-ESRGAN (xinntao/Real-ESRGAN, BSD-3). Generative 4x super-resolution.

Everything runs on the CPU with ONNX Runtime, one thread by default, because the cPanel
CloudLinux account limits processes and threads. Large images are processed in overlapping
tiles so memory stays bounded.
"""
import gc
import math
import resource
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from django.conf import settings
from PIL import Image, ImageOps

HF = 'https://huggingface.co'


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str
    size: int
    sha256: str


MODELS = {
    'colorize': [
        ModelFile(
            'ddcolor_tiny.onnx',
            f'{HF}/irhamtri/ddcolor-onnx/resolve/69aab83e33f971e8683940681d307b9c71078911/'
            'ddcolor-tiny-512-mixed.onnx',
            122952682, '9b1cdc6b006d8802433349f7eebe16ac2a3f86f52d050d6ca5d8abd91c1b1a60',
        ),
    ],
    'denoise_faithful': [
        ModelFile(
            'scunet_color_real_psnr.onnx',
            f'{HF}/Heliosoph/scunet-onnx/resolve/6d11417ee2fbcc73783c502a238ac115097754fe/'
            'scunet_color_real_psnr.onnx',
            3798678, '231be201ab413dbc999d7951caa9844846b93a12a40a41e037d6b5888ed4e88c',
        ),
        ModelFile(
            'scunet_color_real_psnr.onnx.data',
            f'{HF}/Heliosoph/scunet-onnx/resolve/6d11417ee2fbcc73783c502a238ac115097754fe/'
            'scunet_color_real_psnr.onnx.data',
            73138176, '98825ea1210b641c71e5f052f582c70c49fd44b35387ebe2c034268c17df3feb',
        ),
    ],
    'denoise_strong': [
        ModelFile(
            'scunet_color_real_gan.onnx',
            f'{HF}/Heliosoph/scunet-onnx/resolve/6d11417ee2fbcc73783c502a238ac115097754fe/'
            'scunet_color_real_gan.onnx',
            3798249, 'e2bf014ad711f99322f2a94304431ffd6766b79ff00bcebb87d1a4f71c127b2d',
        ),
        ModelFile(
            'scunet_color_real_gan.onnx.data',
            f'{HF}/Heliosoph/scunet-onnx/resolve/6d11417ee2fbcc73783c502a238ac115097754fe/'
            'scunet_color_real_gan.onnx.data',
            73138176, '1e8d582046abf4a773215445c248d0f54751a57d69d2a2312ec59f1150256b79',
        ),
    ],
    'upscale_fast': [
        ModelFile(
            'realesr_general_x4v3.onnx',
            f'{HF}/julienkay/Real-ESRGAN-onnx/resolve/1ce5efdac214aba21df96f678ccbb8f823c4ab56/'
            'onnx/realesr-general-x4v3.onnx',
            2452487, '2320f29a244ab02758a81283d627d9d86f4f7621da18f3ff51f48ceff4856a8a',
        ),
    ],
    'upscale_quality': [
        ModelFile(
            'realesrgan_x4plus.onnx',
            f'{HF}/julienkay/Real-ESRGAN-onnx/resolve/1ce5efdac214aba21df96f678ccbb8f823c4ab56/'
            'onnx/RealESRGAN_x4plus.onnx',
            33732421, '249541812cd304f157c230e5019e2710c3ae91204e7f5bb292cd792b4a44cd0d',
        ),
    ],
}

COLORIZE_SIZE = 512
COLOR_SCALE = 0.6
COLOR_MAX_CHROMA = 35.0
COLOR_FAINT = 12.0


class EngineUnavailable(RuntimeError):
    pass


def model_dir():
    return Path(getattr(settings, 'PHOTO_RESTORE_MODEL_DIR', Path(settings.BASE_DIR) / 'photo_models'))


def _threads():
    return max(1, int(getattr(settings, 'PHOTO_RESTORE_THREADS', 1)))


def thread_count():
    return _threads()


def runtime_version():
    try:
        import onnxruntime
    except ImportError:
        return None
    return onnxruntime.__version__


def runtime_available():
    return runtime_version() is not None


def model_ready(key):
    folder = model_dir()
    return all(
        (folder / item.name).is_file() and (folder / item.name).stat().st_size == item.size
        for item in MODELS[key]
    )


def engine_status():
    runtime = runtime_available()
    return {
        'runtime': runtime,
        'models': {key: model_ready(key) for key in MODELS},
        'ready': runtime and all(model_ready(key) for key in MODELS),
    }


_sessions = {}


def _session(key):
    if key in _sessions:
        return _sessions[key]
    if not runtime_available():
        raise EngineUnavailable('ONNX Runtime is not installed on the server.')
    if not model_ready(key):
        raise EngineUnavailable(f'Model "{key}" is not downloaded. Run manage.py download_photo_models.')
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = _threads()
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.log_severity_level = 3
    # The arena and memory-pattern planner keep large buffers alive; the shared host's
    # memory limit kills the process (silently, SIGKILL) when they grow.
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    session = ort.InferenceSession(
        str(model_dir() / MODELS[key][0].name), sess_options=options, providers=['CPUExecutionProvider'],
    )
    _sessions[key] = session
    return session


def release_sessions():
    """Free model memory between jobs; the shared host has a tight RAM limit."""
    _sessions.clear()


def load_rgb(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
            rgba = image.convert('RGBA')
            background = Image.new('RGB', rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel('A'))
            return background
        return image.convert('RGB')


# --- colour space -----------------------------------------------------------------------------

_RGB_TO_XYZ = np.array([
    [0.4124564, 0.3575761, 0.1804375],
    [0.2126729, 0.7151522, 0.0721750],
    [0.0193339, 0.1191920, 0.9503041],
], dtype=np.float32)
_XYZ_TO_RGB = np.linalg.inv(_RGB_TO_XYZ).astype(np.float32)
_WHITE = np.array([0.95047, 1.0, 1.08883], dtype=np.float32)
_DELTA = 6.0 / 29.0


def _srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def rgb_to_lab(rgb):
    """rgb: float32 HxWx3 in 0..1 -> L, a, b float32 arrays."""
    xyz = _srgb_to_linear(rgb) @ _RGB_TO_XYZ.T / _WHITE
    f = np.where(xyz > _DELTA ** 3, np.cbrt(xyz), xyz / (3 * _DELTA ** 2) + 4.0 / 29.0)
    lightness = 116.0 * f[..., 1] - 16.0
    return (
        lightness.astype(np.float32),
        (500.0 * (f[..., 0] - f[..., 1])).astype(np.float32),
        (200.0 * (f[..., 1] - f[..., 2])).astype(np.float32),
    )


def lab_to_rgb(lightness, a, b):
    fy = (lightness + 16.0) / 116.0
    f = np.stack([fy + a / 500.0, fy, fy - b / 200.0], axis=-1)
    xyz = np.where(f > _DELTA, f ** 3, 3 * _DELTA ** 2 * (f - 4.0 / 29.0)) * _WHITE
    return _linear_to_srgb(xyz @ _XYZ_TO_RGB.T).astype(np.float32)


def _resize_channel(channel, size):
    return np.asarray(Image.fromarray(channel.astype(np.float32), mode='F').resize(size, Image.BILINEAR))


# --- stages ------------------------------------------------------------------------------------

def colorize(image, strength, progress=lambda fraction: None):
    session = _session('colorize')
    progress(0.1)
    small = np.asarray(image.resize((COLORIZE_SIZE, COLORIZE_SIZE), Image.BICUBIC), dtype=np.float32) / 255.0
    small_l, _, _ = rgb_to_lab(small)
    zeros = np.zeros_like(small_l)
    grey = lab_to_rgb(small_l, zeros, zeros).transpose(2, 0, 1)[None]
    name = session.get_inputs()[0].name
    ab = session.run(None, {name: np.ascontiguousarray(grey, dtype=np.float32)})[0][0]
    progress(0.6)

    width, height = image.size
    a = _resize_channel(ab[0], (width, height)) * COLOR_SCALE
    b = _resize_channel(ab[1], (width, height)) * COLOR_SCALE
    out = np.empty((height, width, 3), dtype=np.uint8)
    source = np.asarray(image)
    strip = 512
    for top in range(0, height, strip):
        rows = slice(top, min(top + strip, height))
        rgb = source[rows].astype(np.float32) / 255.0
        lightness, _, _ = rgb_to_lab(rgb)
        sa, sb = a[rows], b[rows]
        chroma = np.sqrt(sa * sa + sb * sb)
        limit = np.minimum(COLOR_MAX_CHROMA, np.maximum(lightness, 0.0) * 0.6 + 4.0)
        scale = np.where(chroma > limit, limit / np.maximum(chroma, 1e-6), 1.0)
        fade = np.clip((chroma - COLOR_FAINT * 0.5) / (COLOR_FAINT * 0.5), 0.0, 1.0)
        factor = scale * fade * strength
        colored = lab_to_rgb(lightness, sa * factor, sb * factor)
        out[rows] = np.clip(colored * 255.0 + 0.5, 0, 255).astype(np.uint8)
    progress(1.0)
    return Image.fromarray(out)


def _tiled(session, image, scale, tile, overlap, align, progress):
    source = np.asarray(image)
    height, width = source.shape[:2]
    out = np.empty((height * scale, width * scale, 3), dtype=np.uint8)
    rows = list(range(0, height, tile))
    cols = list(range(0, width, tile))
    total = len(rows) * len(cols)
    name = session.get_inputs()[0].name
    done = 0
    for y0 in rows:
        y1 = min(y0 + tile, height)
        for x0 in cols:
            x1 = min(x0 + tile, width)
            py0, py1 = max(0, y0 - overlap), min(height, y1 + overlap)
            px0, px1 = max(0, x0 - overlap), min(width, x1 + overlap)
            patch = source[py0:py1, px0:px1].astype(np.float32) / 255.0
            ph, pw = patch.shape[:2]
            pad_h, pad_w = (-ph) % align, (-pw) % align
            if pad_h or pad_w:
                patch = np.pad(patch, ((0, pad_h), (0, pad_w), (0, 0)), mode='edge')
            tensor = np.ascontiguousarray(patch.transpose(2, 0, 1)[None])
            result = session.run(None, {name: tensor})[0][0]
            oy, ox = (y0 - py0) * scale, (x0 - px0) * scale
            region = result[:, oy:oy + (y1 - y0) * scale, ox:ox + (x1 - x0) * scale]
            out[y0 * scale:y1 * scale, x0 * scale:x1 * scale] = np.clip(
                region.transpose(1, 2, 0) * 255.0 + 0.5, 0, 255,
            ).astype(np.uint8)
            done += 1
            progress(done / total)
    return Image.fromarray(out)


def denoise(image, strength, mode='faithful', progress=lambda fraction: None):
    session = _session('denoise_strong' if mode == 'strong' else 'denoise_faithful')
    cleaned = _tiled(session, image, scale=1, tile=256, overlap=32, align=64, progress=progress)
    if strength >= 0.999:
        return cleaned
    return Image.blend(image, cleaned, max(0.0, strength))


def upscale(image, scale, mode='fast', progress=lambda fraction: None):
    session = _session('upscale_quality' if mode == 'quality' else 'upscale_fast')
    tile = 128 if mode == 'quality' else 192
    enlarged = _tiled(session, image, scale=4, tile=tile, overlap=12, align=1, progress=progress)
    if scale == 4:
        return enlarged
    width, height = image.size
    return enlarged.resize((width * scale, height * scale), Image.LANCZOS)


def fit_for_output(image, scale, max_output_pixels):
    """Shrink the input so the upscaled result stays under the pixel budget."""
    width, height = image.size
    output = width * height * scale * scale
    if output <= max_output_pixels:
        return image, False
    factor = math.sqrt(max_output_pixels / output)
    size = (max(1, int(width * factor)), max(1, int(height * factor)))
    return image.resize(size, Image.LANCZOS), True


def run_pipeline(image, options, progress=lambda fraction: None, max_output_pixels=None,
                 log=lambda message: None):
    """Apply the enabled stages in order. ``options`` is a validated settings dict."""
    stages = [key for key in ('colorize', 'denoise', 'upscale') if options[key]['enabled']]
    if not stages:
        raise ValueError('Enable at least one function.')
    notes = []
    for index, key in enumerate(stages):
        def stage_progress(fraction, index=index):
            progress((index + max(0.0, min(1.0, fraction))) / len(stages))

        if index:
            release_sessions()
            gc.collect()
        log(f'Stage {key} on {image.size[0]}x{image.size[1]} ...')
        stage_started = time.monotonic()
        settings_for = options[key]
        if key == 'colorize':
            image = colorize(image, settings_for['strength'] / 100.0, stage_progress)
        elif key == 'denoise':
            image = denoise(image, settings_for['strength'] / 100.0, settings_for['mode'], stage_progress)
        else:
            scale = settings_for['scale']
            if max_output_pixels:
                image, shrunk = fit_for_output(image, scale, max_output_pixels)
                if shrunk:
                    notes.append('The input was reduced before upscaling to stay within the size limit.')
            image = upscale(image, scale, settings_for['mode'], stage_progress)
        log(f'Stage {key} finished in {time.monotonic() - stage_started:.1f}s, '
            f'peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB')
    progress(1.0)
    return image, notes
