from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import FormView

from uma.utils import get_client_ip

from .forms import ContactForm
from .models import ContactsPage
from .services import (
    ContactEmailDeliveryError,
    ContactEmailService,
    ContactMessageData,
)


@method_decorator(ensure_csrf_cookie, name="dispatch")
class ContactView(FormView):
    """Відображає сторінку контактів та обробляє форму зворотного зв'язку."""

    template_name = "contacts/contacts.html"
    form_class = ContactForm
    http_method_names = ["get", "post"]

    _SUPPORTED_LANGS = ("uk", "en")
    _LOCALIZED_FIELDS = (
        "title",
        "content",
        "content_sidebar",
        "operating_mode",
        "lunch_break",
    )

    def form_valid(self, form: ContactForm) -> JsonResponse:
        message_data = ContactMessageData(
            username=form.cleaned_data["username"],
            email=form.cleaned_data["email"],
            subject=form.cleaned_data["subject"],
            message=form.cleaned_data["message"],
            ip_address=get_client_ip(self.request),
            user_id=(
                self.request.user.pk if self.request.user.is_authenticated else None
            ),
        )
        try:
            ContactEmailService(message_data).send()
        except ContactEmailDeliveryError:
            return JsonResponse(
                {
                    "error": _(
                        "Не вдалося надіслати повідомлення. Спробуйте пізніше."
                    )
                },
                status=503,
            )
        return JsonResponse({"status": "ok"}, status=200)

    def form_invalid(self, form: ContactForm) -> JsonResponse:
        return JsonResponse({"errors": form.errors}, status=400)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        contacts_page = ContactsPage.objects.first()
        lang_code = getattr(self.request, "LANGUAGE_CODE", "uk")
        if lang_code not in self._SUPPORTED_LANGS:
            lang_code = "uk"

        context["data"] = contacts_page
        context["lang_code"] = lang_code
        for field_name in self._LOCALIZED_FIELDS:
            context[field_name] = (
                getattr(contacts_page, f"{field_name}_{lang_code}", "") or ""
                if contacts_page is not None
                else ""
            )
        return context
