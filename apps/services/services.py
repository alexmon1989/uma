import datetime
import logging
import os
import uuid
from zipfile import ZipFile

from django.conf import settings
from django.db import connections

from apps.my_auth.services import UserService
from apps.search.dataclasses import ApplicationDocument
from apps.search.services.doc_download import DocumentReceiveDateService

from .models import OriginalDocumentDownloadLog

logger = logging.getLogger(__name__)


class OriginalDocumentService:
    """Сервіс для отримання та формування оригіналів документів з Є-Архіву."""

    _SPEZ_FLOW_CHANNEL_ID: int = 9
    _SPEZ_DOC_TYPE_CODES: tuple[int, ...] = (2350, 94, 95, 2174, 174)
    _ZAYAVKI_DOC_OBJ_TYPE_MAP: dict[int, int] = {
        1: 1,  # Винаходи
        8: 2,  # Корисні моделі
        2: 4,  # Торговельні марки
    }

    def __init__(self, sec_code: str, user_id: int | None = None):
        self.sec_code = sec_code
        self.user_id = user_id

    def create_original_document_archive(self) -> str:
        """Отримує оригінал документа, ЕЦП, зберігає їх на диск у вигляді архіву та повертає шлях до архіву."""
        with connections['e_archive'].cursor() as cursor:
            cursor.execute("EXEC ext.uma_getOriginalDocument %s", [self.sec_code])

            rows = cursor.fetchall()
            if not rows:
                return ''

            filename = f"{uuid.uuid4()}.zip"
            dir_path = os.path.join(
                settings.MEDIA_ROOT,
                'original_documents'
            )
            os.makedirs(dir_path, exist_ok=True)
            file_path = os.path.join(dir_path, filename)

            with ZipFile(file_path, 'w') as zip_:
                while rows:
                    for row in rows:
                        if row[2]:
                            zip_.writestr(row[1], row[2])
                    if cursor.nextset():
                        rows = cursor.fetchall()
                    else:
                        rows = None

            return os.path.join(
                settings.MEDIA_URL,
                'original_documents',
                filename
            )

    def _is_privileged_user(self) -> bool:
        """Перевіряє, чи є користувач VIP або представником НАЗК (їхні завантаження не встановлюють дату отримання)."""
        if not self.user_id:
            return False
        user_groups = UserService.get_user_groups(self.user_id)
        if "НАЗК" in user_groups or "Посадовці (чиновники)" in user_groups:
            return True
        user = UserService.get_user_or_anonymous(self.user_id)
        return bool(getattr(user, "is_vip", lambda: False)())

    def get_spez_document_info(self) -> tuple[int, ApplicationDocument] | None:
        """Повертає (obj_type_id, ApplicationDocument), якщо документ підлягає фіксації дати отримання за каналом «СПЕЗ»."""
        query = """
            SELECT
                z_d.idDocTypeCODE,
                z_d.idObjType,
                e_a.regNum,
                z_d.idDoc,
                e_a.idFlowChannel
            FROM
                EArchive AS e_a
                INNER JOIN ZayavkiDOC AS z_d ON z_d.idDoc = e_a.idDoc
            WHERE
                e_a.SecurityNumber = %s
        """
        with connections["e_archive"].cursor() as cursor:
            cursor.execute(query, [self.sec_code])
            row = cursor.fetchone()

        if not row:
            return None

        doc_type_code, zayavki_obj_type, reg_num, id_doc, flow_channel = row
        if (
            flow_channel != self._SPEZ_FLOW_CHANNEL_ID
            or doc_type_code not in self._SPEZ_DOC_TYPE_CODES
            or zayavki_obj_type not in self._ZAYAVKI_DOC_OBJ_TYPE_MAP
        ):
            return None

        obj_type_id = self._ZAYAVKI_DOC_OBJ_TYPE_MAP[zayavki_obj_type]
        app_doc = ApplicationDocument(
            id_doc_cead=id_doc,
            reg_number=reg_num,
        )
        return obj_type_id, app_doc

    def should_set_receive_date(self) -> bool:
        """Перевіряє, чи потрібно встановлювати дату отримання для документа (звичайний користувач, канал СПЕЗ і дата ще не встановлена)."""
        if self._is_privileged_user():
            return False

        spez_info = self.get_spez_document_info()
        if not spez_info:
            return False

        obj_type_id, app_doc = spez_info
        receive_date_service = DocumentReceiveDateService(
            obj_type_id=obj_type_id,
            doc=app_doc,
        )
        return receive_date_service.get_receive_date() is None


class OriginalDocumentSetReceiveDateService:
    """Сервіс для встановлення дати отримання документа, завантаженого за ідентифікатором (SecurityNumber)."""

    def __init__(self, log_id: int) -> None:
        self.log_id = log_id

    def execute(self) -> None:
        """Встановлює дату отримання у зовнішніх БД для запису логу з need_set_receive_date='yes'."""
        log = OriginalDocumentDownloadLog.objects.filter(
            id=self.log_id,
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        ).first()
        if not log:
            return

        spez_info = OriginalDocumentService(log.sec_code, user_id=log.user_id).get_spez_document_info()
        if not spez_info:
            return

        obj_type_id, app_doc = spez_info
        receive_date = log.downloaded_at or datetime.datetime.now()

        try:
            DocumentReceiveDateService(
                obj_type_id=obj_type_id,
                doc=app_doc,
            ).set_receive_date(receive_date)

            log.need_set_receive_date = (
                OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_UPDATED
            )
            log.save(update_fields=["need_set_receive_date", "updated_at"])
        except Exception:
            logger.exception(
                "Помилка встановлення дати отримання для документа за sec_code=%s (log_id=%s)",
                log.sec_code,
                self.log_id,
            )


def original_document_download_log_create(
    *,
    sec_code: str,
    user_id: int | None = None,
    ip_address: str | None = None,
    user_agent: str = '',
    file_path: str = '',
    need_set_receive_date: str = OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_NO,
) -> OriginalDocumentDownloadLog:
    """Створює запис у журналі успішних отримань оригіналів документів."""
    return OriginalDocumentDownloadLog.objects.create(
        sec_code=sec_code,
        user_id=user_id,
        ip_address=ip_address,
        user_agent=user_agent or '',
        file_path=file_path,
        need_set_receive_date=need_set_receive_date,
    )
