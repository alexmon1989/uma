import datetime
import logging
import os
import time
from typing import Any
from zipfile import ZipFile

from django.conf import settings
from django.db import connections
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _
from elasticsearch import Elasticsearch
from elasticsearch_dsl import Q, Search

from apps.classifiers.services import document_types_disabled_nacp
from apps.my_auth.services import UserService
from apps.search.dataclasses import (
    ApplicationDocument,
    ServiceExecuteResult,
)
from apps.search.models import OrderDocument, OrderService
from apps.search.services.doc_access import UserDocAccessService

logger = logging.getLogger(__name__)


class DocumentReceiveDateService:
    """Сервіс для отримання та запису дати доставки (отримання адресатом) документа і перевірки каналу «СПЕЗ»."""

    _INV_UM_OBJ_TYPES: tuple[int, ...] = (1, 2)
    _TM_ID_OBJ_TYPES: tuple[int, ...] = (4, 6)
    _TM_OBJ_TYPE: int = 4
    _SPEZ_FLOW_CHANNEL_ID: int = 9

    def __init__(self, obj_type_id: int, doc: ApplicationDocument) -> None:
        self.obj_type_id = obj_type_id
        self.doc = doc

    def get_receive_date(self) -> datetime.datetime | None:
        """Повертає дату отримання документа залежно від типу об'єкта або None."""
        if self.obj_type_id in self._INV_UM_OBJ_TYPES:
            return self._get_receive_date_inv_um()
        if self.obj_type_id in self._TM_ID_OBJ_TYPES:
            return self._get_receive_date_tm_id()
        return None

    def _get_receive_date_tm_id(self) -> datetime.datetime | None:
        """Отримує з ЦЕАД дату отримання документа для ТМ та промислових зразків."""
        if not self.doc.id_doc_cead:
            return None

        query = "SELECT receive_date FROM ls_delivery_dates WHERE idDoc = %s"
        with connections["e_archive"].cursor() as cursor:
            cursor.execute(query, [self.doc.id_doc_cead])
            row = cursor.fetchone()
            if row and row[0]:
                return row[0]
        return None

    def _get_receive_date_inv_um(self) -> datetime.datetime | None:
        """Отримує дату отримання документа для винаходів та корисних моделей з БД VP3."""
        if not self.doc.reg_number:
            return None

        query = "EXEC [dbo].[ext_sis_getDocumentDateReceive] %s"
        with connections["vp3"].cursor() as cursor:
            cursor.execute(query, [self.doc.reg_number])
            row = cursor.fetchone()
            if row and row[0]:
                return row[0]
        return None

    def is_spez_channel(self) -> bool:
        """Перевіряє в БД Е-Архіву, чи відправлено документ каналом листування «СПЕЗ» (idFlowChannel == 9)."""
        if not self.doc.reg_number:
            return False

        query = "SELECT idFlowChannel FROM EArchive WHERE regNum = %s"
        with connections["e_archive"].cursor() as cursor:
            cursor.execute(query, [self.doc.reg_number])
            row = cursor.fetchone()
            return bool(row and row[0] == self._SPEZ_FLOW_CHANNEL_ID)

    def set_receive_date(
        self, receive_date: datetime.datetime | None = None
    ) -> None:
        """Записує дату отримання документа у відповідні БД залежно від типу об'єкта."""
        target_date = receive_date or datetime.datetime.now()
        if self.obj_type_id in self._INV_UM_OBJ_TYPES:
            self._set_receive_date_inv_um(target_date)
        elif self.obj_type_id == self._TM_OBJ_TYPE:
            self._set_receive_date_tm(target_date)

    def _set_receive_date_inv_um(self, receive_date: datetime.datetime) -> None:
        """Записує дату отримання документа для винаходів та корисних моделей у БД VP3."""
        if not self.doc.reg_number:
            return

        query = (
            "EXEC [dbo].[ext_sis_SetDocumentDateReceive] "
            "@reg_number = %s, @date_receive = %s"
        )
        formatted_date = receive_date.strftime("%Y-%m-%dT%H:%M:%S")
        with connections["vp3"].cursor() as cursor:
            cursor.execute(query, [self.doc.reg_number, formatted_date])

    def _set_receive_date_tm(self, receive_date: datetime.datetime) -> None:
        """Записує дату отримання документа для ТМ у БД prod_erp_cms_claim та Е-Архів."""
        if self.doc.reg_number:
            timestamp = int(receive_date.timestamp())
            claim_query = """
                UPDATE fv_claim_document
                SET delivered_at = %s, document_status = 'DST015'
                WHERE doc_reg_number = %s
                  AND (delivered_at IS NULL OR delivered_at = 0)
            """
            with connections["prod_erp_cms_claim"].cursor() as cursor:
                cursor.execute(claim_query, [timestamp, self.doc.reg_number])

        if self.doc.id_doc_cead:
            formatted_date = receive_date.strftime("%Y-%m-%dT%H:%M:%S")
            e_archive_query = """
                UPDATE ls_delivery_dates
                SET receive_date = %s
                WHERE idDoc = %s
                  AND receive_date IS NULL
            """
            with connections["e_archive"].cursor() as cursor:
                cursor.execute(
                    e_archive_query, [formatted_date, self.doc.id_doc_cead]
                )


class DownloadDocumentsService:
    """Сервіс для перевірки доступності та завантаження документів заявки з EArchive (ЦЕАД)."""

    # Типи документів, для яких перевіряється наявність дати доставки адресату
    _DOC_TYPES_TO_CHECK: tuple[str, ...] = (
        "Т-8",
        "Т-19",
        "П-8",
        "П-19",
        "В-8",
        "В-9",
        "В-50",
    )

    # Типи документів, які дозволено завантажувати без дати отримання за наявності каналу «СПЕЗ»
    _SPEZ_DOC_TYPES: tuple[str, ...] = (
        "Т-8",
        "Т-19",
        "В-8",
        "В-9",
        "В-50",
    )

    _INV_UM_LD_OBJ_TYPES: tuple[int, ...] = (1, 2, 3)
    _TM_ID_GEO_DOCFLOW_ROOT: dict[int, str] = {
        4: "TradeMark",
        5: "Geo",
        6: "Design",
    }

    def __init__(self) -> None:
        self.cead_ids: list[int] = []
        self.application_id: int | None = None
        self.application_data: dict[str, Any] = {}
        self.user_id: int | None = None
        self.user: Any = None
        self.user_ip_address: str = ""
        self.documents: list[ApplicationDocument] = []
        self.documents_wo_receive_date: list[ApplicationDocument] = []
        self.docs_to_set_receive_date: list[ApplicationDocument] = []
        self.order: OrderService | None = None
        self.es_client = Elasticsearch(
            settings.ELASTIC_HOST, timeout=settings.ELASTIC_TIMEOUT
        )

    def _set_application(self) -> None:
        """Отримує дані заявки з ElasticSearch за self.application_id."""
        q = Q("bool", must=[Q("match", _id=self.application_id)])
        s = (
            Search(index=settings.ELASTIC_INDEX_NAME)
            .using(self.es_client)
            .query(q)
            .execute()
        )
        self.application_data = s[0].to_dict() if s else {}

    def _extract_docs_from_records(
        self,
        records: list[dict[str, Any]],
        record_key: str,
        id_key: str,
        title_key: str,
        reg_key: str,
    ) -> list[ApplicationDocument]:
        """Витягує список ApplicationDocument із сирого списку записів документообігу."""
        documents: list[ApplicationDocument] = []
        for item in records:
            record = item.get(record_key, {})
            cead_id = record.get(id_key)
            if cead_id:
                documents.append(
                    ApplicationDocument(
                        title=record.get(title_key),
                        reg_number=record.get(reg_key),
                        id_doc_cead=cead_id,
                    )
                )
        return documents

    def _fetch_parent_claim_documents(self, app_number: str) -> list[ApplicationDocument]:
        """Завантажує документи заявки (obj_state == 1) для охоронного документа (obj_state == 2)."""
        q = Q(
            "query_string",
            query=f"search_data.obj_state:1 AND search_data.app_number:{app_number}",
        )
        s = (
            Search(index=settings.ELASTIC_INDEX_NAME)
            .using(self.es_client)
            .query(q)
            .execute()
        )
        if not s:
            return []

        app_hit = s[0].to_dict()
        raw_docs = app_hit.get("DOCFLOW", {}).get("DOCUMENTS", [])
        return self._extract_docs_from_records(
            raw_docs,
            record_key="DOCRECORD",
            id_key="DOCIDDOCCEAD",
            title_key="DOCTYPE",
            reg_key="DOCREGNUMBER",
        )

    def _set_application_documents(self) -> None:
        """Формує повний список документів заявки (self.documents) залежно від типу об'єкта."""
        obj_type_id = self.application_data.get("Document", {}).get("idObjType")
        documents: list[ApplicationDocument] = []

        if obj_type_id in self._INV_UM_LD_OBJ_TYPES:
            raw_docs = self.application_data.get("DOCFLOW", {}).get("DOCUMENTS", [])
            documents.extend(
                self._extract_docs_from_records(
                    raw_docs,
                    record_key="DOCRECORD",
                    id_key="DOCIDDOCCEAD",
                    title_key="DOCTYPE",
                    reg_key="DOCREGNUMBER",
                )
            )
            # Якщо це охоронний документ, додаємо також документи відповідної заявки
            search_data = self.application_data.get("search_data", {})
            if search_data.get("obj_state") == 2 and search_data.get("app_number"):
                documents.extend(
                    self._fetch_parent_claim_documents(search_data["app_number"])
                )

        elif obj_type_id in self._TM_ID_GEO_DOCFLOW_ROOT:
            root_key = self._TM_ID_GEO_DOCFLOW_ROOT[obj_type_id]
            raw_docs = (
                self.application_data.get(root_key, {})
                .get("DocFlow", {})
                .get("Documents", [])
            )
            documents.extend(
                self._extract_docs_from_records(
                    raw_docs,
                    record_key="DocRecord",
                    id_key="DocIdDocCEAD",
                    title_key="DocType",
                    reg_key="DocRegNumber",
                )
            )

        self.documents = documents

    def _check_correct_cead_ids(self) -> bool:
        """Перевіряє, чи всі запитані документи (self.cead_ids) належать заявці."""
        app_cead_ids = {
            int(doc.id_doc_cead)
            for doc in self.documents
            if doc.id_doc_cead is not None
        }
        return all(int(cead_id) in app_cead_ids for cead_id in self.cead_ids)

    def _get_requested_documents(self) -> list[ApplicationDocument]:
        """Повертає список документів заявки, запитаних користувачем для завантаження."""
        requested_docs: list[ApplicationDocument] = []
        for id_doc_cead in self.cead_ids:
            target_id = int(id_doc_cead)
            for doc in self.documents:
                if doc.id_doc_cead is not None and int(doc.id_doc_cead) == target_id:
                    requested_docs.append(doc)
        return requested_docs

    def _format_error_message(
        self, single_message: str, multi_message: str, items: list[str]
    ) -> str:
        """Формує повідомлення про помилку для одного або декількох документів."""
        if len(self.cead_ids) == 1:
            return single_message
        items_html = "".join(f"<br>- {item}" for item in items)
        return f"{multi_message}{items_html}"

    def _is_privileged_user(self) -> bool:
        """Перевіряє, чи є користувач VIP або представником НАЗК (скачують без перевірки та запису дати отримання)."""
        user_groups = UserService.get_user_groups(self.user_id)
        if "НАЗК" in user_groups or "Посадовці (чиновники)" in user_groups:
            return True
        if self.user is not None and getattr(self.user, "is_vip", lambda: False)():
            return True
        return False

    def _get_nacp_error(self) -> tuple[str, str] | None:
        """Перевіряє, чи дозволені запитані документи для завантаження представникам НАЗК."""
        user_groups = UserService.get_user_groups(self.user_id)
        if "НАЗК" not in user_groups:
            return None

        doc_titles = [
            (doc.title or "").replace("\r\n", "")
            for doc in self._get_requested_documents()
        ]
        obj_type_id = self.application_data["Document"]["idObjType"]
        disabled_docs = document_types_disabled_nacp(doc_titles, obj_type_id)
        if not disabled_docs:
            return None

        message = self._format_error_message(
            single_message=_(
                "Завантаження неможливе, "
                "оскільки документ не дозволений для завантаження представникам НАЗК."
            ),
            multi_message=_(
                "Завантаження неможливе, оскільки у списку для завантаження є документ(и), "
                "що не дозволений(і) для завантаження представникам НАЗК:"
            ),
            items=list(disabled_docs),
        )
        return "nacp_disabled", message

    def _matches_doc_types(
        self, doc: ApplicationDocument, doc_types: tuple[str, ...]
    ) -> bool:
        """Перевіряє, чи містить назва документа один із переданих кодів типів (з урахуванням варіантів без дефіса)."""
        if not doc.title:
            return False
        normalized_title = doc.title.replace("-", "")
        return any(
            doc_type.replace("-", "") in normalized_title for doc_type in doc_types
        )

    def _requires_receive_date_check(self, doc: ApplicationDocument) -> bool:
        """Визначає, чи підлягає документ перевірці наявності дати отримання адресатом."""
        return self._matches_doc_types(doc, self._DOC_TYPES_TO_CHECK)

    def _is_spez_doc_type(self, doc: ApplicationDocument) -> bool:
        """Визначає, чи належить документ до типів, які дозволено завантажувати за каналом «СПЕЗ»."""
        return self._matches_doc_types(doc, self._SPEZ_DOC_TYPES)

    def _set_docs_wo_receive_date(self) -> None:
        """Встановлює список неотриманих документів та список документів «СПЕЗ» для запису дати отримання."""
        self.documents_wo_receive_date = []
        self.docs_to_set_receive_date = []
        obj_type_id = self.application_data["Document"]["idObjType"]

        for doc in self._get_requested_documents():
            if self._requires_receive_date_check(doc):
                service = DocumentReceiveDateService(obj_type_id=obj_type_id, doc=doc)
                if not service.get_receive_date():
                    if self._is_spez_doc_type(doc) and service.is_spez_channel():
                        self.docs_to_set_receive_date.append(doc)
                    else:
                        self.documents_wo_receive_date.append(doc)

    def _get_no_receive_date_error(self) -> tuple[str, str] | None:
        """Перевіряє наявність дати отримання у документів (для звичайних користувачів та заявок з obj_state == 1)."""
        if self.application_data.get("search_data", {}).get("obj_state") != 1:
            return None

        if self._is_privileged_user():
            return None

        self._set_docs_wo_receive_date()
        if not self.documents_wo_receive_date:
            return None

        items = [
            f"{doc.title} ({doc.reg_number})"
            for doc in self.documents_wo_receive_date
        ]
        message = self._format_error_message(
            single_message=_(
                "Завантаження неможливе, оскільки документ не був отриманий адресатом."
            ),
            multi_message=_(
                "Завантаження неможливе, оскільки у списку для завантаження є документ(и), "
                "що не був(ли) отримані адресатом:"
            ),
            items=items,
        )
        return "no_receive_date", message

    def _get_error_downloading(self) -> tuple[str, str] | None:
        """Перевіряє, чи всі запитані документи можуть бути завантажені. Повертає кортеж з даними помилки або None."""
        return self._get_nacp_error() or self._get_no_receive_date_error()

    def _create_order(self) -> None:
        """Створює замовлення в «Столі Замовлень» та проставляє ознаку need_set_receive_date для документів."""
        self.order = OrderService(
            user_id=self.user_id,
            ip_user=self.user_ip_address,
            app_id=self.application_id,
        )
        self.order.save()

        cead_ids_to_update = (
            set()
            if self._is_privileged_user()
            else {
                int(doc.id_doc_cead)
                for doc in self.docs_to_set_receive_date
                if doc.id_doc_cead is not None
            }
        )
        for cead_id in self.cead_ids:
            need_update = (
                OrderDocument.NEED_SET_RECEIVE_DATE_YES
                if int(cead_id) in cead_ids_to_update
                else OrderDocument.NEED_SET_RECEIVE_DATE_NO
            )
            OrderDocument.objects.create(
                order=self.order,
                id_cead_doc=cead_id,
                need_set_receive_date=need_update,
            )

    def _wait_order_completed(self, attempts: int = 10, timeout: int = 2) -> bool:
        """Очікує виконання замовлення зовнішнім сервісом «Стіл Замовлень»."""
        for attempt in range(attempts + 1):
            self.order.refresh_from_db()
            if self.order.order_completed:
                return True
            if attempt < attempts:
                time.sleep(timeout)
        return False

    def _create_zip(self) -> str:
        """Створює ZIP-архів із документами виконаного замовлення та повертає його відносний URL."""
        user_id_str = str(self.order.user_id)
        order_id_str = str(self.order.id)
        file_zip_name = f"docs_{order_id_str}.zip"

        file_path_zip = os.path.join(
            settings.ORDERS_ROOT,
            user_id_str,
            order_id_str,
            file_zip_name,
        )
        source_dir = os.path.join(
            settings.DOCUMENTS_MOUNT_FOLDER,
            "OrderService",
            user_id_str,
            order_id_str,
        )

        with ZipFile(file_path_zip, "w") as zip_:
            for document in self.order.orderdocument_set.all():
                zip_.write(
                    os.path.join(source_dir, document.file_name),
                    f"{document.file_name}",
                )

        return reverse(
            "search:download_order_archive",
            kwargs={"order_id": self.order.id, "file_name": file_zip_name},
        )

    def execute(
        self,
        cead_ids: list[int],
        application_id: int,
        user_id: int,
        user_ip_address: str,
        lang_code: str,
    ) -> ServiceExecuteResult:
        """Виконує повний процес перевірки та підготовки архіву документів заявки."""
        translation.activate(lang_code)
        self.cead_ids = [int(cead_id) for cead_id in cead_ids]
        self.application_id = application_id
        self.user_id = user_id
        self.user_ip_address = user_ip_address

        # 1. Отримання даних заявки з ElasticSearch
        self._set_application()
        if not self.application_data:
            return ServiceExecuteResult.fail("no_access")

        # 2. Перевірка прав доступу користувача до заявки
        self.user = UserService.get_user_or_anonymous(user_id)
        if not UserDocAccessService(self.user, self.application_data).has_access():
            return ServiceExecuteResult.fail("no_access")

        # 3. Отримання списку всіх документів заявки та перевірка запитаних cead_ids
        self._set_application_documents()
        if not self._check_correct_cead_ids():
            return ServiceExecuteResult.fail("wrong_id_doc_cead_list")

        # 4. Перевірка бізнес-обмежень на завантаження (НАЗК, дата отримання, СПЕЗ)
        error_downloading = self._get_error_downloading()
        if error_downloading:
            return ServiceExecuteResult.fail(*error_downloading)

        # 5. Створення та очікування виконання замовлення в «Столі Замовлень»
        self._create_order()
        if not self._wait_order_completed():
            return ServiceExecuteResult.fail("order_fail")

        # 6. Формування архіву з документами
        zip_path = self._create_zip()
        return ServiceExecuteResult.success({"file_path": zip_path})


class DocumentSetReceiveDateService:
    """Сервіс для встановлення дат отримання документів замовлення у зовнішніх БД."""

    def __init__(self, order_id: int) -> None:
        self.order_id = order_id

    def _get_doc_reg_number(self, id_doc_cead: int) -> str | None:
        """Отримує реєстраційний номер документа з БД Е-Архіву за його idDoc."""
        query = "SELECT regNum FROM dbo.EArchive WHERE idDoc = %s"
        with connections["e_archive"].cursor() as cursor:
            cursor.execute(query, [id_doc_cead])
            row = cursor.fetchone()
            return row[0] if row and row[0] else None

    def execute(self) -> None:
        """Проходить по документах замовлення з need_set_receive_date='yes' та записує дату отримання."""
        order = (
            OrderService.objects.select_related("app")
            .filter(id=self.order_id)
            .first()
        )
        if not order or not order.app or not order.app.obj_type_id:
            return

        pending_order_docs = list(
            order.orderdocument_set.filter(
                need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES
            )
        )
        if not pending_order_docs:
            return

        obj_type_id = order.app.obj_type_id
        receive_date = order.downloaded_at or datetime.datetime.now()

        for order_doc in pending_order_docs:
            if not order_doc.id_cead_doc:
                continue

            try:
                reg_number = self._get_doc_reg_number(order_doc.id_cead_doc)
                app_doc = ApplicationDocument(
                    id_doc_cead=order_doc.id_cead_doc,
                    reg_number=reg_number,
                )
                DocumentReceiveDateService(
                    obj_type_id=obj_type_id,
                    doc=app_doc,
                ).set_receive_date(receive_date)

                order_doc.need_set_receive_date = (
                    OrderDocument.NEED_SET_RECEIVE_DATE_UPDATED
                )
                order_doc.save(update_fields=["need_set_receive_date"])
            except Exception:
                logger.exception(
                    "Помилка встановлення дати отримання для документа id_cead_doc=%s (замовлення id=%s)",
                    order_doc.id_cead_doc,
                    self.order_id,
                )
