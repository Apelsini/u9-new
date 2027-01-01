"""ASCII-only file names: Cyrillic is transliterated, spaces and other symbols become underscores.

Downloaded torrents keep their original names on disk, which breaks on hosts where Python
runs with an ASCII filesystem encoding and makes links long and unreadable once URL-encoded.
"""
import os
import re

_CYRILLIC = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo', 'ж': 'zh',
    'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o',
    'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts',
    'ч': 'ch', 'ш': 'sh', 'щ': 'shch', 'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu',
    'я': 'ya', 'і': 'i', 'ї': 'yi', 'є': 'ye', 'ґ': 'g', 'ў': 'u',
}
_UNSAFE = re.compile(r'[^A-Za-z0-9._-]+')
_REPEATED = re.compile(r'_{2,}')
MAX_NAME_LENGTH = 150


def transliterate(text):
    result = []
    for char in text:
        lower = char.lower()
        if lower in _CYRILLIC:
            value = _CYRILLIC[lower]
            result.append(value.capitalize() if char != lower and value else value)
        else:
            result.append(char)
    return ''.join(result)


def ascii_filename(name, fallback='file'):
    """``Двенадцать свиданий.avi`` -> ``Dvenadtsat_svidaniy.avi``."""
    stem, extension = os.path.splitext(name)
    if not re.fullmatch(r'\.[A-Za-z0-9]{1,16}', extension or ''):
        stem, extension = name, ''
    clean = _UNSAFE.sub('_', transliterate(stem).replace(' ', '_'))
    clean = _REPEATED.sub('_', clean).strip('._-')
    clean = clean[:MAX_NAME_LENGTH - len(extension)] or fallback
    return f'{clean}{extension.lower()}'
