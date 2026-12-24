"""Reversible short codes for profile hashcodes.

This module was listed in .gitignore and never committed, so every fresh clone
failed with "ModuleNotFoundError: No module named 'polls.usrhash'". It only uses
the standard library and keeps the ``cypher``/``uncypher``/``codeword``/
``uncodeword`` API expected by authentication.views, polls.views and templates.
"""
import base64

_ALPHABET = '0123456789abcdefghijklmnopqrstuvwxyz'
_MULTIPLIER = 7919
_OFFSET = 104729
_CODEWORD_KEY = b'u9.by-codeword-key'


def _to_base36(number):
    if number == 0:
        return _ALPHABET[0]
    digits = []
    while number:
        number, remainder = divmod(number, 36)
        digits.append(_ALPHABET[remainder])
    return ''.join(reversed(digits))


def _from_base36(text):
    text = str(text).strip().lower()
    if not text:
        raise ValueError('empty code')
    return int(text, 36)


def cypher(value):
    """Encode a non-negative integer (e.g. a profile id) into a short hashcode."""
    number = int(value)
    if number < 0:
        raise ValueError('value must be non-negative')
    return _to_base36(number * _MULTIPLIER + _OFFSET)


def uncypher(code):
    """Decode a value produced by :func:`cypher` back into the integer."""
    return (_from_base36(code) - _OFFSET) // _MULTIPLIER


def codeword(text):
    """Encode a text string into a URL-safe token."""
    data = str(text).encode('utf-8')
    scrambled = bytes(byte ^ _CODEWORD_KEY[index % len(_CODEWORD_KEY)] for index, byte in enumerate(data))
    return base64.urlsafe_b64encode(scrambled).decode('ascii').rstrip('=')


def uncodeword(token):
    """Decode a token produced by :func:`codeword`."""
    padded = str(token) + '=' * (-len(str(token)) % 4)
    data = base64.urlsafe_b64decode(padded.encode('ascii'))
    return bytes(byte ^ _CODEWORD_KEY[index % len(_CODEWORD_KEY)] for index, byte in enumerate(data)).decode('utf-8')
