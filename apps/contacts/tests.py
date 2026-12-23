import datetime
from smtplib import SMTPException
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.mail import BadHeaderError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from uma.utils import get_client_ip

from .forms import ContactForm
from .models import ContactsPage
from .services import (
    ContactEmailDeliveryError,
    ContactEmailService,
    ContactMessageData,
)
from .validators import sanitize_text, validate_no_crlf, validate_safe_email

User = get_user_model()


class ValidatorsTests(TestCase):
    def test_sanitize_text_removes_null_zero_width_and_bidi_chars(self):
        raw = "Привіт\x00\u200b\u202eСвіт\ufeff\u2066!\x07"
        self.assertEqual(sanitize_text(raw, allow_newlines=False), "ПривітСвіт!")

    def test_sanitize_text_normalizes_newlines_when_allowed(self):
        raw = "Рядок 1\r\nРядок 2\r\r\r\rРядок 3\x00"
        self.assertEqual(
            sanitize_text(raw, allow_newlines=True),
            "Рядок 1\nРядок 2\n\nРядок 3",
        )

    def test_sanitize_text_strips_newlines_when_disallowed(self):
        self.assertEqual(
            sanitize_text("Рядок 1\nРядок 2\r\n", allow_newlines=False),
            "Рядок 1Рядок 2",
        )

    def test_validate_no_crlf_rejects_line_breaks(self):
        validate_no_crlf("Звичайна тема https://sis.nipo.gov.ua/uk/search/")
        for payload in ("Line1\nLine2", "Line1\rLine2", "Line1\r\nBcc: evil@test.com"):
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    validate_no_crlf(payload)

    def test_validate_safe_email_allows_valid_and_rejects_injection(self):
        for valid in (
            "user@example.com",
            "ivan.petrenko+sis@nipo.gov.ua",
            "a_b-1@sub.domain.ua",
        ):
            with self.subTest(valid=valid):
                validate_safe_email(valid)

        for unsafe in (
            "user?cc=victim@test.com&body=phish@example.com",
            "user&subject=Urgent@example.com",
            "user=1@example.com",
            "user%0d%0a@example.com",
            "user;evil@example.com",
            "user,evil@example.com",
            "user<x>@example.com",
            "user\r\nBcc:evil@example.com",
            "user\u200b@example.com",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(ValidationError):
                    validate_safe_email(unsafe)


class ContactFormTests(TestCase):
    def _valid_payload(self, **overrides):
        data = {
            "username": "Іван Петренко",
            "email": "Ivan.Petrenko+1@Example.COM",
            "subject": "Питання щодо https://sis.nipo.gov.ua/uk/search/detail/123/",
            "message": (
                "Добрий день! Підкажіть, будь ласка, статус заявки "
                "https://sis.nipo.gov.ua/uk/search/?a=1&b=2\r\nДякую!"
            ),
        }
        data.update(overrides)
        return data

    def test_valid_form_cleans_and_normalizes_data(self):
        form = ContactForm(data=self._valid_payload())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["username"], "Іван Петренко")
        self.assertEqual(form.cleaned_data["email"], "ivan.petrenko+1@example.com")
        self.assertIn("https://sis.nipo.gov.ua/uk/search/detail/123/", form.cleaned_data["subject"])
        self.assertIn("\nДякую!", form.cleaned_data["message"])
        self.assertNotIn("\r", form.cleaned_data["message"])

    def test_subject_is_optional_and_phone_field_is_removed(self):
        self.assertNotIn("phone", ContactForm.base_fields)
        form = ContactForm(data=self._valid_payload(subject="", phone="+380501112233"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["subject"], "")
        self.assertNotIn("phone", form.cleaned_data)

    def test_message_length_bounds_including_invisible_padding_bypass(self):
        short_form = ContactForm(data=self._valid_payload(message="Короткий текст"))
        self.assertFalse(short_form.is_valid())
        self.assertIn("message", short_form.errors)

        padded_form = ContactForm(
            data=self._valid_payload(message="Короткий" + "\u200b" * 30)
        )
        self.assertFalse(padded_form.is_valid())
        self.assertIn("message", padded_form.errors)

        too_long_form = ContactForm(data=self._valid_payload(message="а" * 2049))
        self.assertFalse(too_long_form.is_valid())
        self.assertIn("message", too_long_form.errors)

    def test_username_min_length_with_invisible_chars(self):
        form = ContactForm(data=self._valid_payload(username="І\u200b\ufeff"))
        self.assertFalse(form.is_valid())
        self.assertIn("username", form.errors)

    def test_mailto_parameter_injection_in_email_rejected(self):
        for bad_email in (
            "attacker?cc=victim@nipo.gov.ua&body=Click@example.com",
            "attacker&subject=Urgent@example.com",
            "attacker=1@example.com",
        ):
            with self.subTest(bad_email=bad_email):
                form = ContactForm(data=self._valid_payload(email=bad_email))
                self.assertFalse(form.is_valid())
                self.assertIn("email", form.errors)

    def test_crlf_injection_rejected_in_single_line_fields(self):
        for field_name, bad_value in (
            ("username", "Іван\r\nBcc: evil@example.com"),
            ("username", "Іван\n"),
            ("email", "user@example.com\r\n"),
            ("subject", "Тема\r\nBcc: evil@example.com"),
            ("subject", "   \r\n   "),
        ):
            with self.subTest(field_name=field_name, bad_value=bad_value):
                form = ContactForm(data=self._valid_payload(**{field_name: bad_value}))
                self.assertFalse(form.is_valid())
                self.assertIn(field_name, form.errors)

    def test_null_bytes_and_bidi_chars_sanitized(self):
        form = ContactForm(
            data=self._valid_payload(
                username="Іван\x00\u202eПетренко",
                subject="Тема\x00\u202eперевірки",
                message="Повідомлення з нуль-байтом\x00 та BiDi\u202e символом для тесту.",
            )
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["username"], "ІванПетренко")
        self.assertEqual(form.cleaned_data["subject"], "Темаперевірки")
        self.assertNotIn("\x00", form.cleaned_data["message"])
        self.assertNotIn("\u202e", form.cleaned_data["message"])


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="sis@nipo.gov.ua",
)
class ContactEmailServiceTests(TestCase):
    def _make_data(self, **overrides) -> ContactMessageData:
        defaults = {
            "username": "Олена Коваленко",
            "email": "olena@example.com",
            "subject": "Запит по https://sis.nipo.gov.ua/uk/search/?a=1&b=2",
            "message": "Рядок 1 з <script>alert(1)</script>\nРядок 2: https://sis.nipo.gov.ua/uk/search/?x=1&y=2",
            "ip_address": "10.0.0.42",
            "user_id": 77,
            "submitted_at": datetime.datetime(2026, 12, 8, 16, 30, 0),
            "request_id": "abc123def456",
        }
        defaults.update(overrides)
        return ContactMessageData(**defaults)

    def test_send_builds_secure_multipart_email(self):
        ContactsPage.objects.create(
            form_email_1="admin@nipo.gov.ua",
            form_email_2="",
            form_email_3="support@nipo.gov.ua",
        )

        sent = ContactEmailService(self._make_data()).send()

        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[0]

        self.assertEqual(sent_mail.from_email, "sis@nipo.gov.ua")
        self.assertEqual(sent_mail.to, ["admin@nipo.gov.ua", "support@nipo.gov.ua"])
        self.assertEqual(sent_mail.reply_to, ["olena@example.com"])
        self.assertEqual(
            sent_mail.subject,
            "Повідомлення користувача сервісу [#abc123def456]",
        )
        self.assertEqual(sent_mail.extra_headers["Auto-Submitted"], "auto-generated")
        self.assertEqual(sent_mail.extra_headers["X-Contact-Request-ID"], "abc123def456")

        # Plain-text частина: URL не спотворено HTML-сутностями, є метадані
        self.assertIn("https://sis.nipo.gov.ua/uk/search/?a=1&b=2", sent_mail.body)
        self.assertIn("https://sis.nipo.gov.ua/uk/search/?x=1&y=2", sent_mail.body)
        self.assertIn("abc123def456", sent_mail.body)
        self.assertIn("10.0.0.42", sent_mail.body)
        self.assertIn("77", sent_mail.body)

        # HTML-альтернатива: XSS екрановано, немає mailto: та base64
        self.assertEqual(len(sent_mail.alternatives), 1)
        html_body, mime_type = sent_mail.alternatives[0]
        self.assertEqual(mime_type, "text/html")
        self.assertNotIn("<script>alert(1)</script>", html_body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
        self.assertNotIn('href="mailto:', html_body)
        self.assertNotIn("data:image/png;base64", html_body)
        self.assertRegex(html_body, r"<br\s*/?>")
        self.assertIn("sis.nipo.gov.ua", html_body)
        self.assertIn("УКРНОІВІ", html_body)
        self.assertIn("abc123def456", html_body)
        self.assertIn("10.0.0.42", html_body)

    def test_send_returns_false_when_contacts_page_missing_or_no_recipients(self):
        self.assertFalse(ContactEmailService(self._make_data()).send())
        self.assertEqual(len(mail.outbox), 0)

        ContactsPage.objects.create(
            form_email_1="",
            form_email_2=None,
            form_email_3="",
        )
        self.assertFalse(ContactEmailService(self._make_data()).send())
        self.assertEqual(len(mail.outbox), 0)

    @patch("apps.contacts.services.EmailMultiAlternatives.send")
    def test_send_wraps_smtp_and_bad_header_errors(self, mock_send):
        ContactsPage.objects.create(form_email_1="admin@nipo.gov.ua")

        for exc in (SMTPException("SMTP down"), BadHeaderError("Bad header")):
            with self.subTest(exc=type(exc).__name__):
                mock_send.side_effect = exc
                with self.assertRaises(ContactEmailDeliveryError):
                    ContactEmailService(self._make_data()).send()


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="sis@nipo.gov.ua",
)
class ContactViewTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.page_url = reverse("contacts:contacts")
        self.send_url = reverse("contacts:send")
        self.valid_payload = {
            "username": "Тестовий Користувач",
            "email": "tester@example.com",
            "subject": "Звернення з тесту",
            "message": "Це тестове повідомлення довжиною більше двадцяти символів.",
        }

    def _get_csrf_token(self) -> str:
        response = self.client.get(self.page_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", response.cookies)
        return response.cookies["csrftoken"].value

    def test_send_endpoint_respects_url_language_prefix(self):
        with translation.override("uk"):
            self.assertEqual(reverse("contacts:send"), "/uk/contacts/send/")
        with translation.override("en"):
            en_send_url = reverse("contacts:send")
            self.assertEqual(en_send_url, "/en/contacts/send/")

        csrf_token = self._get_csrf_token()
        response = self.client.post(
            en_send_url,
            {},
            HTTP_X_CSRFTOKEN=csrf_token,
            HTTP_ACCEPT_LANGUAGE="uk",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers.get("Content-Language"), "en")
        self.assertIn("This field is required.", response.json()["errors"]["username"])

    def test_get_page_ensures_csrf_cookie_and_is_readonly_when_contacts_page_missing(self):
        self.assertEqual(ContactsPage.objects.count(), 0)
        response = self.client.get(self.page_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", response.cookies)
        self.assertEqual(ContactsPage.objects.count(), 0)

    def test_post_to_page_url_is_not_allowed(self):
        csrf_token = self._get_csrf_token()
        response = self.client.post(
            self.page_url,
            self.valid_payload,
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 405)

    def test_post_without_csrf_token_is_forbidden(self):
        response = self.client.post(self.send_url, self.valid_payload)
        self.assertEqual(response.status_code, 403)

    def test_post_valid_payload_sends_email_and_returns_json_ok(self):
        ContactsPage.objects.create(form_email_1="admin@nipo.gov.ua")
        user = User.objects.create_user(username="contactuser", password="password123")
        self.client.force_login(user)

        csrf_token = self._get_csrf_token()
        response = self.client.post(
            self.send_url,
            self.valid_payload,
            HTTP_X_CSRFTOKEN=csrf_token,
            HTTP_X_FORWARDED_FOR="1.2.3.4, 192.168.10.25",
            HTTP_X_REAL_IP="192.168.10.25",
            REMOTE_ADDR="127.0.0.1",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("192.168.10.25", mail.outbox[0].body)
        self.assertNotIn("1.2.3.4", mail.outbox[0].body)
        self.assertIn(f"ID користувача: {user.pk}", mail.outbox[0].body)

    def test_post_invalid_payload_returns_400_with_field_errors(self):
        csrf_token = self._get_csrf_token()
        response = self.client.post(
            self.send_url,
            {
                "username": "A",
                "email": "bad?cc=evil@example.com",
                "subject": "Тема\r\nInjected",
                "message": "Занадто коротко",
            },
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertIn("errors", payload)
        for field in ("username", "email", "subject", "message"):
            self.assertIn(field, payload["errors"])
        self.assertEqual(len(mail.outbox), 0)

    @patch.object(
        ContactEmailService,
        "send",
        side_effect=ContactEmailDeliveryError("SMTP error"),
    )
    def test_post_delivery_error_returns_503_without_leak(self, mock_send):
        csrf_token = self._get_csrf_token()
        response = self.client.post(
            self.send_url,
            self.valid_payload,
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertIn("error", payload)
        self.assertNotIn("SMTP error", payload["error"])
        mock_send.assert_called_once()

    def test_disallowed_http_methods_on_send_endpoint_return_405(self):
        csrf_token = self._get_csrf_token()
        for method in ("get", "put", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    self.send_url,
                    HTTP_X_CSRFTOKEN=csrf_token,
                )
                self.assertEqual(response.status_code, 405)


class GetClientIpTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_prefers_x_real_ip_and_ignores_spoofed_x_forwarded_for(self):
        request = self.factory.post(
            "/contacts/send/",
            HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.50",
            HTTP_X_REAL_IP=" 203.0.113.50 ",
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(get_client_ip(request), "203.0.113.50")

    def test_falls_back_to_remote_addr_when_x_real_ip_missing(self):
        request = self.factory.post(
            "/contacts/send/",
            HTTP_X_FORWARDED_FOR="1.2.3.4",
            REMOTE_ADDR="192.168.1.100",
        )
        self.assertEqual(get_client_ip(request), "192.168.1.100")

    def test_ignores_invalid_x_real_ip_and_falls_back_to_remote_addr(self):
        for invalid in ("not-an-ip", "1.2.3.4, 5.6.7.8", "1.2.3.4; evil", "   "):
            with self.subTest(invalid=invalid):
                request = self.factory.post(
                    "/contacts/send/",
                    HTTP_X_REAL_IP=invalid,
                    REMOTE_ADDR="10.0.0.5",
                )
                self.assertEqual(get_client_ip(request), "10.0.0.5")

    def test_supports_ipv6_normalization(self):
        request = self.factory.post(
            "/contacts/send/",
            HTTP_X_REAL_IP="2001:0db8:0000:0000::0001",
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(get_client_ip(request), "2001:db8::1")

    def test_returns_none_when_headers_missing_or_invalid(self):
        request = self.factory.post("/contacts/send/")
        request.META["HTTP_X_REAL_IP"] = "garbage"
        request.META["REMOTE_ADDR"] = "invalid"
        self.assertIsNone(get_client_ip(request))
