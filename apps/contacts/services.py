import datetime
import logging
import uuid
from dataclasses import dataclass, field
from smtplib import SMTPException
from typing import Any

from django.conf import settings
from django.core.mail import BadHeaderError, EmailMultiAlternatives
from django.template import loader

from .models import ContactsPage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContactMessageData:
    """Структуровані та очищені дані звернення з форми контактів."""

    username: str
    email: str
    subject: str
    message: str
    ip_address: str | None = None
    user_id: int | None = None
    submitted_at: datetime.datetime = field(default_factory=datetime.datetime.now)
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


class ContactEmailDeliveryError(Exception):
    """Помилка формування або надсилання електронного листа форми контактів."""


class ContactEmailService:
    """Сервіс формування та безпечного надсилання листів із форми контактів."""

    EMAIL_SUBJECT_PREFIX = "Повідомлення користувача сервісу"
    TEXT_TEMPLATE = "contacts/email/contacts.txt"
    HTML_TEMPLATE = "contacts/email/contacts.html"

    def __init__(self, data: ContactMessageData) -> None:
        self.data = data

    def get_recipients(self) -> list[str]:
        """Повертає дедуплікований список email-отримувачів із налаштувань сторінки контактів."""
        contacts_page = ContactsPage.objects.first()
        if contacts_page is None:
            logger.warning(
                "ContactsPage не налаштовано; лист не надіслано (request_id=%s)",
                self.data.request_id,
            )
            return []

        raw_emails = (
            contacts_page.form_email_1,
            contacts_page.form_email_2,
            contacts_page.form_email_3,
        )
        recipients: list[str] = []
        seen: set[str] = set()
        for raw_email in raw_emails:
            if not raw_email:
                continue
            cleaned = raw_email.strip()
            if not cleaned or "\r" in cleaned or "\n" in cleaned:
                continue
            normalized_key = cleaned.lower()
            if normalized_key not in seen:
                seen.add(normalized_key)
                recipients.append(cleaned)

        if not recipients:
            logger.warning(
                "У ContactsPage не вказано жодного email отримувача (request_id=%s)",
                self.data.request_id,
            )

        return recipients

    def _build_context(self) -> dict[str, Any]:
        return {
            "username": self.data.username,
            "email": self.data.email,
            "subject": self.data.subject,
            "message": self.data.message,
            "ip_address": self.data.ip_address,
            "user_id": self.data.user_id,
            "submitted_at": self.data.submitted_at,
            "request_id": self.data.request_id,
        }

    def build_email(self, recipients: list[str]) -> EmailMultiAlternatives:
        """Формує multipart-лист (text/plain + text/html) із захищеними заголовками."""
        context = self._build_context()
        text_body = loader.render_to_string(self.TEXT_TEMPLATE, context)
        html_body = loader.render_to_string(self.HTML_TEMPLATE, context)

        email_message = EmailMultiAlternatives(
            subject=f"{self.EMAIL_SUBJECT_PREFIX} [#{self.data.request_id}]",
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            reply_to=[self.data.email],
            headers={
                "Auto-Submitted": "auto-generated",
                "X-Contact-Request-ID": self.data.request_id,
            },
        )
        email_message.attach_alternative(html_body, "text/html")
        return email_message

    def send(self) -> bool:
        """Надсилає лист отримувачам. Повертає True у разі успіху або False, якщо отримувачів немає."""
        recipients = self.get_recipients()
        if not recipients:
            return False

        try:
            email_message = self.build_email(recipients)
            email_message.send(fail_silently=False)
        except BadHeaderError as exc:
            logger.error(
                "Виявлено небезпечний заголовок під час формування листа контактів (request_id=%s)",
                self.data.request_id,
            )
            raise ContactEmailDeliveryError(
                "Некоректні заголовки електронного листа."
            ) from exc
        except (SMTPException, OSError, Exception) as exc:
            logger.exception(
                "Помилка надсилання листа з форми контактів (request_id=%s)",
                self.data.request_id,
            )
            raise ContactEmailDeliveryError(
                "Помилка надсилання електронного листа."
            ) from exc

        return True
