import re
import unicodedata

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

# Невидимі символи нульової ширини та BiDi-керування (використовуються для обходу перевірок і підміни тексту)
_INVISIBLE_AND_BIDI_RE = re.compile(
    r"[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]"
)

# Символи, заборонені в email для захисту від mailto: parameter injection та header injection
_UNSAFE_EMAIL_CHARS_RE = re.compile(r'[\s?&=%<>,;"\\]')

# Надмірна кількість порожніх рядків поспіль
_EXCESSIVE_NEWLINES_RE = re.compile(r"\n{3,}")


def sanitize_text(value: str, *, allow_newlines: bool = False) -> str:
    """Нормалізує Unicode (NFC), видаляє небезпечні керуючі, невидимі та BiDi-символи."""
    if not value:
        return ""

    normalized = unicodedata.normalize("NFC", value)

    if allow_newlines:
        normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")

    normalized = _INVISIBLE_AND_BIDI_RE.sub("", normalized)

    allowed_controls = ("\n", "\t") if allow_newlines else ()
    cleaned_chars = [
        ch
        for ch in normalized
        if unicodedata.category(ch) != "Cc" or ch in allowed_controls
    ]
    cleaned = "".join(cleaned_chars)

    if allow_newlines:
        cleaned = _EXCESSIVE_NEWLINES_RE.sub("\n\n", cleaned)

    return cleaned.strip()


def validate_no_crlf(value: str) -> None:
    """Забороняє символи перенесення рядка (захист від SMTP Header Injection)."""
    if "\r" in value or "\n" in value:
        raise ValidationError(
            _("Поле не може містити переноси рядків."),
            code="crlf_not_allowed",
        )


def validate_safe_email(value: str) -> None:
    """Перевіряє відсутність небезпечних для mailto: та заголовків email символів."""
    validate_no_crlf(value)

    if _UNSAFE_EMAIL_CHARS_RE.search(value) or _INVISIBLE_AND_BIDI_RE.search(value):
        raise ValidationError(
            _("E-Mail містить недопустимі символи."),
            code="unsafe_email",
        )

    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ValidationError(
            _("E-Mail містить недопустимі символи."),
            code="unsafe_email",
        )
