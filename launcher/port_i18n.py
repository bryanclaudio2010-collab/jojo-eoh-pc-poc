"""The launcher's translations, with English as the fallback (the texts: port_i18n_texts.py)."""
import ctypes
import locale

from port_i18n_texts import TEXTS


LANGUAGES = [
    ('', 'Automatic (Windows)'),
    ('en', 'English'),
    ('es', 'Español'),
    ('pt', 'Português'),
    ('fr', 'Français'),
    ('ru', 'Русский'),
    ('de', 'Deutsch'),
    ('it', 'Italiano'),
    ('ja', '日本語'),
]
# Windows primary language ids -> launcher codes (a language without a translation falls back to English).
WINDOWS_LANGUAGES = {0x19: 'ru', 0x01: 'ar', 0x0a: 'es', 0x16: 'pt', 0x0c: 'fr', 0x07: 'de', 0x10: 'it',
                     0x15: 'pl', 0x1f: 'tr', 0x04: 'zh', 0x11: 'ja', 0x12: 'ko'}
TRANSLATIONS = TEXTS


def language_code(value=''):
    if value in {code for code, _name in LANGUAGES if code}:
        return value
    code = windows_language()
    if code is None:
        current = locale.getlocale()[0] or 'en'
        code = current.split('_', 1)[0].lower()
    return code if code in TRANSLATIONS else 'en'


def windows_language():
    """The Windows display language as a launcher code, None off Windows. locale.getlocale() gives
    Windows names there ('Spanish_Spain'), so Automatic always picked English (review 2026-11-04)."""
    try:
        primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3ff
    except (AttributeError, OSError):
        return None
    return WINDOWS_LANGUAGES.get(primary, 'en')


def translate(language, text):
    return TRANSLATIONS.get(language, {}).get(text, text)
