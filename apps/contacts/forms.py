from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .validators import sanitize_text, validate_no_crlf, validate_safe_email


class ContactForm(forms.Form):
    """Форма зворотного зв'язку з валідацією та санітизацією вхідних даних."""

    USERNAME_MIN_LENGTH = 2
    USERNAME_MAX_LENGTH = 100
    EMAIL_MAX_LENGTH = 100
    SUBJECT_MAX_LENGTH = 150
    MESSAGE_MIN_LENGTH = 20
    MESSAGE_MAX_LENGTH = 2048

    username = forms.CharField(
        min_length=USERNAME_MIN_LENGTH,
        max_length=USERNAME_MAX_LENGTH,
    )
    email = forms.EmailField(
        max_length=EMAIL_MAX_LENGTH,
    )
    subject = forms.CharField(
        max_length=SUBJECT_MAX_LENGTH,
        required=False,
    )
    message = forms.CharField(
        min_length=MESSAGE_MIN_LENGTH,
        max_length=MESSAGE_MAX_LENGTH,
    )

    def _check_raw_no_crlf(self, field_name: str) -> None:
        raw_value = self.data.get(self.add_prefix(field_name))
        if isinstance(raw_value, str):
            validate_no_crlf(raw_value)

    def clean_username(self) -> str:
        self._check_raw_no_crlf("username")
        value = self.cleaned_data["username"]
        validate_no_crlf(value)
        cleaned = sanitize_text(value, allow_newlines=False)
        if not cleaned:
            raise ValidationError(
                self.fields["username"].error_messages["required"],
                code="required",
            )
        if len(cleaned) < self.USERNAME_MIN_LENGTH:
            raise ValidationError(
                _("Ім'я має містити щонайменше %(limit_value)d символи."),
                code="min_length",
                params={"limit_value": self.USERNAME_MIN_LENGTH},
            )
        return cleaned

    def clean_email(self) -> str:
        self._check_raw_no_crlf("email")
        value = self.cleaned_data["email"]
        validate_safe_email(value)
        return sanitize_text(value, allow_newlines=False).lower()

    def clean_subject(self) -> str:
        self._check_raw_no_crlf("subject")
        value = self.cleaned_data.get("subject", "")
        if not value:
            return ""
        validate_no_crlf(value)
        return sanitize_text(value, allow_newlines=False)

    def clean_message(self) -> str:
        value = self.cleaned_data["message"]
        cleaned = sanitize_text(value, allow_newlines=True)
        if not cleaned:
            raise ValidationError(
                self.fields["message"].error_messages["required"],
                code="required",
            )
        if len(cleaned) < self.MESSAGE_MIN_LENGTH:
            raise ValidationError(
                _("Мінімальна довжина повідомлення має складати не менше %(limit_value)d символів."),
                code="min_length",
                params={"limit_value": self.MESSAGE_MIN_LENGTH},
            )
        return cleaned
