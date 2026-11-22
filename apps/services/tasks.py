import os
from celery import shared_task
from django.urls import reverse

from .models import OriginalDocumentDownloadLog
from .services import (
    OriginalDocumentService,
    OriginalDocumentSetReceiveDateService,
    original_document_download_log_create,
)


@shared_task
def get_original_document(
    sec_code: str,
    user_id: int | None = None,
    ip: str | None = None,
    user_agent: str = '',
) -> str:
    """Отримує оригінал документа, ЕЦП, зберігає їх на диск у вигляді архіву та повертає URL для завантаження."""
    print('Creating archive...')
    service = OriginalDocumentService(sec_code, user_id=user_id)
    archive_path = service.create_original_document_archive()
    print('archive_path', archive_path)
    if not archive_path:
        return ''

    need_set_receive_date = (
        OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES
        if service.should_set_receive_date()
        else OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_NO
    )
    log = original_document_download_log_create(
        sec_code=sec_code,
        user_id=user_id,
        ip_address=ip,
        user_agent=user_agent,
        file_path=archive_path,
        need_set_receive_date=need_set_receive_date,
    )
    file_name = os.path.basename(archive_path)
    return reverse(
        "services:download_original_document_archive",
        kwargs={"log_id": log.id, "file_name": file_name},
    )


@shared_task
def set_original_document_receive_date(log_id: int) -> None:
    """Встановлює дату отримання у зовнішніх БД для документа, скачаного за ідентифікатором."""
    OriginalDocumentSetReceiveDateService(log_id=log_id).execute()
