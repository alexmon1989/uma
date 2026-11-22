import datetime
import os
import re
from urllib.parse import quote

from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from uma.utils import get_client_ip

from .models import APIDescription, OriginalDocumentDownloadLog
from .tasks import get_original_document, set_original_document_receive_date


@ensure_csrf_cookie
def original_document(request):
    """Отображает страницу с возможностью загрузки оригинального документа из Е-Архива."""
    return render(
        request,
        'services/original_document/original_document.html',
    )


@require_POST
def generate_original_document(request):
    """Запускает фоновую задачу формирования оригинального документа из Е-Архива."""
    sec_code = request.POST.get('sec_code', '').strip()
    if not re.fullmatch(r'^(?:cr)?\d{10}$', sec_code, re.IGNORECASE):
        return JsonResponse({'error': _('Довжина ідентифікатора документу невірна')}, status=400)

    user_id = request.user.pk if request.user.is_authenticated else None
    ip = get_client_ip(request)
    user_agent = request.META.get('HTTP_USER_AGENT', '')

    task = get_original_document.delay(
        sec_code.upper(),
        user_id=user_id,
        ip=ip,
        user_agent=user_agent,
    )
    return JsonResponse({'task_id': task.id})


def download_original_document_archive(
    request, log_id: int, file_name: str
) -> HttpResponse:
    """Віддає ZIP-архів оригіналу документа через Nginx X-Accel-Redirect, фіксує час скачування та ініціює запис дати отримання."""
    log = get_object_or_404(OriginalDocumentDownloadLog, pk=log_id)
    expected_file_name = os.path.basename(log.file_path)
    if not expected_file_name or file_name != expected_file_name:
        raise Http404

    if log.downloaded_at is None:
        log.downloaded_at = datetime.datetime.now()
        log.save(update_fields=["downloaded_at", "updated_at"])

    if (
        log.need_set_receive_date
        == OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES
    ):
        set_original_document_receive_date.delay(log.id)

    internal_path = f"original_documents/{expected_file_name}"
    encoded_path = quote(internal_path, safe="/")

    response = HttpResponse()
    response["X-Accel-Redirect"] = f"/{encoded_path}"
    response["Content-Type"] = "application/zip"
    response["Content-Disposition"] = f'attachment; filename="{expected_file_name}"'
    return response


def api_description(request):
    data, created = APIDescription.objects.get_or_create()
    lang = request.LANGUAGE_CODE
    return render(
        request,
        'services/api/index.html',
        {
            'title': getattr(data, f"title_{lang}"),
            'content': getattr(data, f"content_{lang}")
        }
    )
