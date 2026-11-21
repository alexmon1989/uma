import datetime
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.http import Http404
from django.test import RequestFactory, TestCase

from apps.search.dataclasses import ApplicationDocument, ServiceExecuteResult
from apps.search.models import OrderDocument
from apps.search.services.doc_download import (
    DocumentReceiveDateService,
    DocumentSetReceiveDateService,
    DownloadDocumentsService,
)
from apps.search.tasks import set_order_documents_receive_date
from apps.search.views import download_order_archive


class ServiceExecuteResultTestCase(TestCase):
    """Тести фабричних методів ServiceExecuteResult."""

    def test_success_factory_method(self):
        res = ServiceExecuteResult.success({"file_path": "/media/docs.zip"})
        self.assertEqual(res.status, "success")
        self.assertEqual(res.data, {"file_path": "/media/docs.zip"})
        self.assertIsNone(res.error)

    def test_fail_factory_method_with_type_and_message(self):
        res = ServiceExecuteResult.fail("no_receive_date", "Повідомлення")
        self.assertEqual(res.status, "error")
        self.assertIsNotNone(res.error)
        self.assertEqual(res.error.error_type, "no_receive_date")
        self.assertEqual(res.error.message, "Повідомлення")
        self.assertIsNone(res.data)

    def test_fail_factory_method_without_args(self):
        res = ServiceExecuteResult.fail()
        self.assertEqual(res.status, "error")
        self.assertIsNone(res.error)
        self.assertIsNone(res.data)


class DocumentReceiveDateServiceTestCase(TestCase):
    """Тести сервісу отримання та встановлення дати доставки документа DocumentReceiveDateService."""

    def test_unsupported_obj_type_returns_none(self):
        doc = ApplicationDocument(title="Т-8", reg_number="123", id_doc_cead=10)
        service = DocumentReceiveDateService(obj_type_id=5, doc=doc)
        self.assertIsNone(service.get_receive_date())

    def test_tm_id_without_cead_id_returns_none(self):
        doc = ApplicationDocument(title="Т-8", reg_number="123", id_doc_cead=None)
        service = DocumentReceiveDateService(obj_type_id=4, doc=doc)
        self.assertIsNone(service.get_receive_date())

    @patch("apps.search.services.doc_download.connections")
    def test_tm_id_returns_receive_date_from_cead(self, mock_connections):
        expected_date = datetime.datetime(2026, 5, 10, 12, 0)
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = (expected_date,)
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )

        doc = ApplicationDocument(title="Т-8", reg_number="123", id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=4, doc=doc)

        self.assertEqual(service.get_receive_date(), expected_date)
        mock_connections.__getitem__.assert_called_with("e_archive")
        mock_cursor.execute.assert_called_once_with(
            "SELECT receive_date FROM ls_delivery_dates WHERE idDoc = %s", [101]
        )

    def test_inv_um_without_reg_number_returns_none(self):
        doc = ApplicationDocument(title="В-8", reg_number=None, id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=1, doc=doc)
        self.assertIsNone(service.get_receive_date())

    @patch("apps.search.services.doc_download.connections")
    def test_inv_um_returns_date_from_vp3_sp(self, mock_connections):
        expected_dt = datetime.datetime(2026, 4, 15, 10, 30)
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = (expected_dt,)
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )

        doc = ApplicationDocument(title="В-8", reg_number="12345/ЗВ/26", id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=1, doc=doc)

        result = service.get_receive_date()
        self.assertEqual(result, expected_dt)
        mock_connections.__getitem__.assert_called_with("vp3")
        mock_cursor.execute.assert_called_once_with(
            "EXEC [dbo].[ext_sis_getDocumentDateReceive] %s", ["12345/ЗВ/26"]
        )

    @patch("apps.search.services.doc_download.connections")
    def test_inv_um_returns_none_when_db_returns_null(self, mock_connections):
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = (None,)
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )

        doc = ApplicationDocument(title="В-8", reg_number="12345/ЗВ/26", id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=1, doc=doc)

        self.assertIsNone(service.get_receive_date())

    @patch("apps.search.services.doc_download.connections")
    def test_is_spez_channel(self, mock_connections):
        mock_cursor = MagicMock()
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )
        doc = ApplicationDocument(title="Т-8", reg_number="309770/ЗМ/26", id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=4, doc=doc)

        # Канал СПЕЗ (idFlowChannel == 9)
        mock_cursor.fetchone.return_value = (9,)
        self.assertTrue(service.is_spez_channel())
        mock_connections.__getitem__.assert_called_with("e_archive")
        mock_cursor.execute.assert_called_with(
            "SELECT idFlowChannel FROM EArchive WHERE regNum = %s", ["309770/ЗМ/26"]
        )

        # Інший канал (idFlowChannel != 9)
        mock_cursor.fetchone.return_value = (1,)
        self.assertFalse(service.is_spez_channel())

    @patch("apps.search.services.doc_download.connections")
    def test_set_receive_date_inv_um(self, mock_connections):
        mock_cursor = MagicMock()
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )
        doc = ApplicationDocument(title="В-8", reg_number="22830/ЗУ/26", id_doc_cead=101)
        service = DocumentReceiveDateService(obj_type_id=1, doc=doc)
        dt = datetime.datetime(2026, 11, 19, 14, 25, 30, 123456)

        service.set_receive_date(dt)

        mock_connections.__getitem__.assert_called_once_with("vp3")
        mock_cursor.execute.assert_called_once_with(
            "EXEC [dbo].[ext_sis_SetDocumentDateReceive] @reg_number = %s, @date_receive = %s",
            ["22830/ЗУ/26", "2026-11-19T14:25:30"],
        )

    @patch("apps.search.services.doc_download.connections")
    def test_set_receive_date_tm(self, mock_connections):
        mock_claim_cursor = MagicMock()
        mock_earchive_cursor = MagicMock()

        def get_conn(alias):
            conn = MagicMock()
            if alias == "prod_erp_cms_claim":
                conn.cursor.return_value.__enter__.return_value = mock_claim_cursor
            elif alias == "e_archive":
                conn.cursor.return_value.__enter__.return_value = mock_earchive_cursor
            return conn

        mock_connections.__getitem__.side_effect = get_conn

        doc = ApplicationDocument(title="Т-8", reg_number="302038/ЗМ/26", id_doc_cead=505)
        service = DocumentReceiveDateService(obj_type_id=4, doc=doc)
        dt = datetime.datetime(2026, 11, 20, 15, 0, 0, 999999)

        service.set_receive_date(dt)

        self.assertEqual(mock_claim_cursor.execute.call_count, 1)
        claim_args = mock_claim_cursor.execute.call_args[0]
        self.assertIn("UPDATE fv_claim_document", claim_args[0])
        self.assertEqual(claim_args[1], [int(dt.timestamp()), "302038/ЗМ/26"])

        self.assertEqual(mock_earchive_cursor.execute.call_count, 1)
        earchive_args = mock_earchive_cursor.execute.call_args[0]
        self.assertIn("UPDATE ls_delivery_dates", earchive_args[0])
        self.assertEqual(earchive_args[1], ["2026-11-20T15:00:00", 505])


class DownloadDocumentsServiceTestCase(TestCase):
    """Тести сервісу завантаження документів DownloadDocumentsService."""

    def setUp(self):
        self.service = DownloadDocumentsService()
        self.service.user_id = 1
        self.service.cead_ids = [101]
        self.service.application_data = {
            "Document": {"idObjType": 1},
            "search_data": {"obj_state": 1},
        }
        self.doc1 = ApplicationDocument(
            title="Т-8 Оповіщення",
            reg_number="12345",
            id_doc_cead=101,
        )
        self.doc2 = ApplicationDocument(
            title="В-19 Висновок",
            reg_number="67890",
            id_doc_cead=102,
        )
        self.service.documents = [self.doc1]

    def test_instance_attributes_are_isolated(self):
        """Перевіряє, що списки документів ініціалізуються на рівні екземпляра, а не класу."""
        s1 = DownloadDocumentsService()
        s2 = DownloadDocumentsService()
        s1.documents.append(self.doc1)
        self.assertEqual(s2.documents, [])

    def test_set_application_documents_for_tm_geo_design(self):
        """Перевіряє уніфіковане витягнення документів для ТМ (4), Гео (5) та ПЗ (6)."""
        cases = (
            (4, "TradeMark"),
            (5, "Geo"),
            (6, "Design"),
        )
        for obj_type_id, root_key in cases:
            with self.subTest(obj_type_id=obj_type_id):
                service = DownloadDocumentsService()
                service.application_data = {
                    "Document": {"idObjType": obj_type_id},
                    root_key: {
                        "DocFlow": {
                            "Documents": [
                                {
                                    "DocRecord": {
                                        "DocType": "Т-8 Повідомлення",
                                        "DocRegNumber": "111",
                                        "DocIdDocCEAD": 555,
                                    }
                                },
                                {"DocRecord": {"DocType": "Без CEAD"}},
                            ]
                        }
                    },
                }
                service._set_application_documents()
                self.assertEqual(len(service.documents), 1)
                self.assertEqual(service.documents[0].id_doc_cead, 555)
                self.assertEqual(service.documents[0].title, "Т-8 Повідомлення")

    @patch.object(DownloadDocumentsService, "_fetch_parent_claim_documents")
    def test_set_application_documents_inv_patent_includes_claim_docs(
        self, mock_fetch_claim
    ):
        """Перевіряє, що для патенту (obj_state == 2) додаються документи заявки (obj_state == 1)."""
        mock_fetch_claim.return_value = [self.doc2]
        service = DownloadDocumentsService()
        service.application_data = {
            "Document": {"idObjType": 1},
            "search_data": {"obj_state": 2, "app_number": "a202400001"},
            "DOCFLOW": {
                "DOCUMENTS": [
                    {
                        "DOCRECORD": {
                            "DOCTYPE": "Патент",
                            "DOCREGNUMBER": "999",
                            "DOCIDDOCCEAD": 101,
                        }
                    }
                ]
            },
        }
        service._set_application_documents()
        mock_fetch_claim.assert_called_once_with("a202400001")
        self.assertEqual(len(service.documents), 2)
        self.assertEqual([d.id_doc_cead for d in service.documents], [101, 102])

    def test_check_correct_cead_ids(self):
        self.service.documents = [self.doc1, self.doc2]
        self.service.cead_ids = [101, 102]
        self.assertTrue(self.service._check_correct_cead_ids())

        self.service.cead_ids = [101, 999]
        self.assertFalse(self.service._check_correct_cead_ids())

    def test_requires_receive_date_check_with_and_without_hyphen(self):
        """Перевіряє розпізнавання типів документів як з дефісом ('Т-8'), так і без нього ('Т8')."""
        for title in ("Т-8 Повідомлення", "Т8 Повідомлення", "[В-50] Рішення", "[В50] Рішення"):
            with self.subTest(title=title):
                doc = ApplicationDocument(title=title, reg_number="1", id_doc_cead=1)
                self.assertTrue(self.service._requires_receive_date_check(doc))

        other_doc = ApplicationDocument(title="В-12 Лист", reg_number="1", id_doc_cead=1)
        self.assertFalse(self.service._requires_receive_date_check(other_doc))

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch("apps.search.services.doc_download.document_types_disabled_nacp")
    def test_nazk_user_with_disabled_doc_single_and_multiple(
        self, mock_disabled_nacp, mock_get_groups
    ):
        mock_get_groups.return_value = ["НАЗК"]
        mock_disabled_nacp.return_value = ["Т-8 Оповіщення"]

        # Одиночний документ
        error = self.service._get_error_downloading()
        self.assertIsNotNone(error)
        self.assertEqual(error[0], "nacp_disabled")
        self.assertNotIn("<br>-", error[1])

        # Декілька документів
        self.service.cead_ids = [101, 102]
        self.service.documents = [self.doc1, self.doc2]
        error_multi = self.service._get_error_downloading()
        self.assertIsNotNone(error_multi)
        self.assertEqual(error_multi[0], "nacp_disabled")
        self.assertIn("<br>- Т-8 Оповіщення", error_multi[1])

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch("apps.search.services.doc_download.document_types_disabled_nacp")
    @patch.object(DownloadDocumentsService, "_set_docs_wo_receive_date")
    def test_nazk_and_vip_skip_receive_date_check_and_do_not_update_db(
        self, mock_set_docs, mock_disabled_nacp, mock_get_groups
    ):
        """Перевіряє, що НАЗК та VIP можуть скачувати будь-які дозволені документи без перевірки та запису дати отримання."""
        mock_disabled_nacp.return_value = []

        # НАЗК
        mock_get_groups.return_value = ["НАЗК"]
        self.assertIsNone(self.service._get_error_downloading())
        mock_set_docs.assert_not_called()
        self.assertEqual(self.service.docs_to_set_receive_date, [])

        # VIP
        mock_get_groups.return_value = ["Посадовці (чиновники)"]
        self.assertIsNone(self.service._get_error_downloading())
        mock_set_docs.assert_not_called()

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch.object(DocumentReceiveDateService, "get_receive_date", return_value=None)
    @patch.object(DocumentReceiveDateService, "is_spez_channel", return_value=True)
    def test_regular_user_can_download_unreceived_spez_doc_and_schedules_date_update(
        self, mock_is_spez, mock_get_date, mock_get_groups
    ):
        """Звичайний користувач може завантажити неотриманий документ каналу «СПЕЗ», і він додається в чергу на запис дати."""
        mock_get_groups.return_value = ["Інші"]

        error = self.service._get_error_downloading()
        self.assertIsNone(error)
        self.assertEqual(self.service.documents_wo_receive_date, [])
        self.assertEqual(self.service.docs_to_set_receive_date, [self.doc1])

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch.object(
        DocumentReceiveDateService,
        "get_receive_date",
        return_value=datetime.datetime(2026, 10, 1, 12, 0),
    )
    @patch.object(DocumentReceiveDateService, "is_spez_channel")
    def test_already_received_doc_is_not_scheduled_for_date_update(
        self, mock_is_spez, mock_get_date, mock_get_groups
    ):
        """Якщо дата отримання вже є, документ завантажується, а повторний запис дати в БД не планується."""
        mock_get_groups.return_value = ["Інші"]

        error = self.service._get_error_downloading()
        self.assertIsNone(error)
        mock_is_spez.assert_not_called()
        self.assertEqual(self.service.docs_to_set_receive_date, [])

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch.object(DocumentReceiveDateService, "get_receive_date", return_value=None)
    @patch.object(DocumentReceiveDateService, "is_spez_channel", return_value=False)
    def test_regular_user_blocked_on_unreceived_non_spez_doc(
        self, mock_is_spez, mock_get_date, mock_get_groups
    ):
        """Якщо дати отримання немає і канал НЕ «СПЕЗ», завантаження блокується з помилкою no_receive_date."""
        mock_get_groups.return_value = ["Інші"]

        error = self.service._get_error_downloading()
        self.assertIsNotNone(error)
        self.assertEqual(error[0], "no_receive_date")
        self.assertEqual(self.service.documents_wo_receive_date, [self.doc1])
        self.assertEqual(self.service.docs_to_set_receive_date, [])

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch.object(DocumentReceiveDateService, "get_receive_date", return_value=None)
    @patch.object(DocumentReceiveDateService, "is_spez_channel", return_value=True)
    def test_p8_p19_blocked_even_if_spez(
        self, mock_is_spez, mock_get_date, mock_get_groups
    ):
        """Документи П-8 та П-19 не входять до переліку дозволених без дати отримання за каналом «СПЕЗ»."""
        mock_get_groups.return_value = ["Інші"]
        p8_doc = ApplicationDocument(title="П-8 Повідомлення", reg_number="111", id_doc_cead=101)
        self.service.documents = [p8_doc]

        error = self.service._get_error_downloading()
        self.assertIsNotNone(error)
        self.assertEqual(error[0], "no_receive_date")
        mock_is_spez.assert_not_called()

    @patch("apps.search.services.doc_download.UserService.get_user_groups")
    @patch("apps.search.services.doc_download.OrderDocument.objects.create")
    @patch("apps.search.services.doc_download.OrderService")
    def test_create_order_sets_need_set_receive_date(
        self, mock_order_cls, mock_order_doc_create, mock_get_groups
    ):
        """Перевіряє проставлення need_set_receive_date ('yes' / 'no') при створенні документів замовлення."""
        mock_get_groups.return_value = ["Інші"]
        mock_order = MagicMock(id=777)
        mock_order_cls.return_value = mock_order

        self.service.cead_ids = [101, 102]
        self.service.docs_to_set_receive_date = [self.doc1]
        self.service._create_order()

        self.assertEqual(mock_order_doc_create.call_count, 2)
        mock_order_doc_create.assert_any_call(
            order=mock_order,
            id_cead_doc=101,
            need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES,
        )
        mock_order_doc_create.assert_any_call(
            order=mock_order,
            id_cead_doc=102,
            need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_NO,
        )

    @patch("apps.search.services.doc_download.ZipFile")
    def test_create_zip_returns_download_order_archive_url(self, mock_zipfile):
        """Перевіряє, що _create_zip повертає URL нової в'юхи download_order_archive."""
        mock_order = MagicMock(id=456, user_id=12)
        mock_order.orderdocument_set.all.return_value = []
        self.service.order = mock_order

        url = self.service._create_zip()
        self.assertEqual(url, "/search/download-order/456/docs_456.zip")

    @patch.object(DownloadDocumentsService, "_set_application")
    def test_execute_returns_no_access_when_application_not_found(self, mock_set_app):
        self.service.application_data = {}
        res = self.service.execute(
            cead_ids=[101],
            application_id=999,
            user_id=1,
            user_ip_address="127.0.0.1",
            lang_code="uk",
        )
        self.assertEqual(res.status, "error")
        self.assertEqual(res.error.error_type, "no_access")


class DocumentSetReceiveDateServiceTestCase(TestCase):
    """Тести сервісу встановлення дат отримання документів замовлення DocumentSetReceiveDateService."""

    @patch("apps.search.services.doc_download.DocumentReceiveDateService.set_receive_date")
    @patch("apps.search.services.doc_download.connections")
    @patch("apps.search.services.doc_download.OrderService.objects")
    def test_execute_updates_receive_date_and_marks_order_doc_updated(
        self, mock_order_objects, mock_connections, mock_set_receive_date
    ):
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = ("309770/ЗМ/26",)
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )

        downloaded_dt = datetime.datetime(2026, 11, 21, 18, 30, 0)
        mock_order_doc = MagicMock(
            id_cead_doc=101,
            need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES,
        )
        mock_order = MagicMock(id=55, downloaded_at=downloaded_dt)
        mock_order.app.obj_type_id = 4
        mock_order.orderdocument_set.filter.return_value = [mock_order_doc]
        mock_order_objects.select_related.return_value.filter.return_value.first.return_value = (
            mock_order
        )

        DocumentSetReceiveDateService(order_id=55).execute()

        mock_cursor.execute.assert_called_once_with(
            "SELECT regNum FROM dbo.EArchive WHERE idDoc = %s", [101]
        )
        mock_set_receive_date.assert_called_once_with(downloaded_dt)
        self.assertEqual(
            mock_order_doc.need_set_receive_date,
            OrderDocument.NEED_SET_RECEIVE_DATE_UPDATED,
        )
        mock_order_doc.save.assert_called_once_with(
            update_fields=["need_set_receive_date"]
        )

    @patch("apps.search.services.doc_download.DocumentReceiveDateService.set_receive_date")
    @patch("apps.search.services.doc_download.connections")
    @patch("apps.search.services.doc_download.OrderService.objects")
    def test_execute_keeps_yes_status_on_db_error(
        self, mock_order_objects, mock_connections, mock_set_receive_date
    ):
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = ("309770/ЗМ/26",)
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = (
            mock_cursor
        )
        mock_set_receive_date.side_effect = RuntimeError("DB unavailable")

        mock_order_doc = MagicMock(
            id_cead_doc=101,
            need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES,
        )
        mock_order = MagicMock(id=55, downloaded_at=datetime.datetime(2026, 11, 21, 18, 30, 0))
        mock_order.app.obj_type_id = 4
        mock_order.orderdocument_set.filter.return_value = [mock_order_doc]
        mock_order_objects.select_related.return_value.filter.return_value.first.return_value = (
            mock_order
        )

        DocumentSetReceiveDateService(order_id=55).execute()

        self.assertEqual(
            mock_order_doc.need_set_receive_date,
            OrderDocument.NEED_SET_RECEIVE_DATE_YES,
        )
        mock_order_doc.save.assert_not_called()


class DownloadOrderArchiveViewAndCommandTestCase(TestCase):
    """Тести контролера download_order_archive, задачі Celery та страховочної команди."""

    def setUp(self):
        self.factory = RequestFactory()

    def test_invalid_filename_raises_404(self):
        request = self.factory.get("/search/download-order/10/wrong.zip")
        request.user = MagicMock(pk=1)
        with self.assertRaises(Http404):
            download_order_archive(request, order_id=10, file_name="wrong.zip")

    @patch("apps.search.views.get_object_or_404")
    def test_forbidden_for_other_user(self, mock_get_order):
        mock_get_order.return_value = MagicMock(id=10, user_id=2)
        request = self.factory.get("/search/download-order/10/docs_10.zip")
        request.user = MagicMock(pk=1)

        response = download_order_archive(request, order_id=10, file_name="docs_10.zip")
        self.assertEqual(response.status_code, 403)

    @patch("apps.search.views.tasks.set_order_documents_receive_date.delay")
    @patch("apps.search.views.get_object_or_404")
    def test_sets_downloaded_at_triggers_task_and_returns_x_accel_redirect(
        self, mock_get_order, mock_task_delay
    ):
        mock_order = MagicMock(id=10, user_id=5, downloaded_at=None)
        mock_order.orderdocument_set.filter.return_value.exists.return_value = True
        mock_get_order.return_value = mock_order

        request = self.factory.get("/search/download-order/10/docs_10.zip")
        request.user = MagicMock(pk=5)

        response = download_order_archive(request, order_id=10, file_name="docs_10.zip")

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(mock_order.downloaded_at)
        mock_order.save.assert_called_once_with(update_fields=["downloaded_at"])
        mock_task_delay.assert_called_once_with(10)
        self.assertEqual(
            response["X-Accel-Redirect"],
            "/OrderService/5/10/docs_10.zip",
        )
        self.assertEqual(response["Content-Type"], "application/zip")

    @patch("apps.search.tasks.DocumentSetReceiveDateService")
    def test_celery_task_calls_service(self, mock_service_cls):
        set_order_documents_receive_date(123)
        mock_service_cls.assert_called_once_with(order_id=123)
        mock_service_cls.return_value.execute.assert_called_once()

    @patch("apps.search.management.commands.set_order_docs_receive_date.DocumentSetReceiveDateService")
    @patch("apps.search.management.commands.set_order_docs_receive_date.OrderService.objects")
    def test_management_command_processes_downloaded_pending_orders(
        self, mock_order_objects, mock_service_cls
    ):
        mock_qs = MagicMock()
        mock_qs.values_list.return_value.distinct.return_value = [11, 22]
        mock_order_objects.filter.return_value = mock_qs

        out = StringIO()
        call_command("set_order_docs_receive_date", stdout=out)

        mock_order_objects.filter.assert_called_once_with(
            downloaded_at__isnull=False,
            orderdocument__need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES,
        )
        self.assertEqual(mock_service_cls.call_count, 2)
        mock_service_cls.assert_any_call(order_id=11)
        mock_service_cls.assert_any_call(order_id=22)
        self.assertIn("Оброблено замовлень: 2", out.getvalue())
