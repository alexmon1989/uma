import datetime
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.http import Http404
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from .models import OriginalDocumentDownloadLog
from .services import (
    OriginalDocumentService,
    OriginalDocumentSetReceiveDateService,
    original_document_download_log_create,
)
from .tasks import get_original_document, set_original_document_receive_date
from .views import download_original_document_archive

User = get_user_model()


class OriginalDocumentViewTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.page_url = reverse('services:original_document')
        self.task_url = reverse('generate_original_document')

    def test_get_page_ensures_csrf_cookie(self):
        response = self.client.get(self.page_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)
        self.assertNotIn('site_key', response.context)
        self.assertNotIn('RECAPTCHA_ENABLED', response.context)

    def test_get_task_endpoint_method_not_allowed(self):
        response = self.client.get(self.task_url)
        self.assertEqual(response.status_code, 405)

    def test_post_without_csrf_token_forbidden(self):
        response = self.client.post(self.task_url, {'sec_code': '1234567890'})
        self.assertEqual(response.status_code, 403)

    @patch('apps.services.views.get_original_document.delay')
    def test_post_with_valid_sec_codes(self, mock_delay):
        mock_task = MagicMock()
        mock_task.id = 'dummy-task-id'
        mock_delay.return_value = mock_task

        valid_codes = [
            '1234567890',
            'CR1234567890',
            'cr1234567890',
            'Cr1234567890',
            '  CR1234567890  ',
        ]

        self.client.get(self.page_url)

        for code in valid_codes:
            response = self.client.post(self.task_url, {'sec_code': code}, follow=True)
            self.assertEqual(response.status_code, 200, f"Failed for code: {code}")
            data = response.json()
            self.assertEqual(data.get('task_id'), 'dummy-task-id')

    def test_post_with_invalid_sec_codes(self):
        self.client.get(self.page_url)

        invalid_codes = [
            '',
            '123',
            '12345678901',
            'ABC1234567890',
            'CR12345',
            'CR12345678901',
            '../../etc/passwd',
            'CR123456789a',
        ]

        for code in invalid_codes:
            response = self.client.post(self.task_url, {'sec_code': code}, follow=True)
            self.assertEqual(response.status_code, 400, f"Expected 400 for code: {code}")
            self.assertEqual(response.json().get('error'), 'Довжина ідентифікатора документу невірна')

    @patch('apps.services.views.get_original_document.delay')
    def test_post_passes_user_ip_and_user_agent_to_task(self, mock_delay):
        mock_task = MagicMock()
        mock_task.id = 'dummy-task-id'
        mock_delay.return_value = mock_task

        user = User.objects.create_user(username='testuser', password='password123')
        self.client.force_login(user)

        self.client.get(self.page_url)
        response = self.client.post(
            self.task_url,
            {'sec_code': '1234567890'},
            HTTP_USER_AGENT='CustomAgent/1.0',
            REMOTE_ADDR='192.168.1.100',
        )
        self.assertEqual(response.status_code, 200)

        mock_delay.assert_called_once_with(
            '1234567890',
            user_id=user.pk,
            ip='192.168.1.100',
            user_agent='CustomAgent/1.0',
        )


class OriginalDocumentServiceTests(TestCase):
    @patch('apps.services.services.connections')
    @patch('apps.services.services.settings')
    def test_service_generates_uuid_filename(self, mock_settings, mock_connections):
        import os
        import re
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            mock_settings.MEDIA_ROOT = temp_dir
            mock_settings.MEDIA_URL = '/media/'

            mock_cursor = MagicMock()
            mock_cursor.fetchall.return_value = [(1, 'test.pdf', b'fake-content')]
            mock_cursor.nextset.return_value = False
            mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = mock_cursor

            service = OriginalDocumentService('CR1234567890')
            result_url = service.create_original_document_archive()

            self.assertTrue(result_url.startswith('/media/original_documents/'))
            filename = os.path.basename(result_url)
            self.assertTrue(re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.zip$', filename))

            full_path = os.path.join(temp_dir, 'original_documents', filename)
            self.assertTrue(os.path.exists(full_path))

    @patch('apps.services.services.connections')
    def test_get_spez_document_info_maps_obj_types_and_filters_spez(self, mock_connections):
        mock_cursor = MagicMock()
        mock_connections.__getitem__.return_value.cursor.return_value.__enter__.return_value = mock_cursor

        # 1 -> 1 (Винаходи), 8 -> 2 (Корисні моделі), 2 -> 4 (ТМ)
        cases = (
            (94, 1, '111/ЗВ/26', 1001, 9, 1),
            (2350, 8, '222/ЗУ/26', 1002, 9, 2),
            (174, 2, '333/ЗМ/26', 1003, 9, 4),
        )
        for doc_type_code, zayavki_obj_type, reg_num, id_doc, flow_channel, expected_obj_type in cases:
            with self.subTest(doc_type_code=doc_type_code, zayavki_obj_type=zayavki_obj_type):
                mock_cursor.fetchone.return_value = (
                    doc_type_code,
                    zayavki_obj_type,
                    reg_num,
                    id_doc,
                    flow_channel,
                )
                info = OriginalDocumentService('3993161126').get_spez_document_info()
                self.assertIsNotNone(info)
                obj_type_id, app_doc = info
                self.assertEqual(obj_type_id, expected_obj_type)
                self.assertEqual(app_doc.id_doc_cead, id_doc)
                self.assertEqual(app_doc.reg_number, reg_num)

        # Не СПЕЗ (idFlowChannel != 9)
        mock_cursor.fetchone.return_value = (174, 2, '333/ЗМ/26', 1003, 1)
        self.assertIsNone(OriginalDocumentService('3993161126').get_spez_document_info())

        # Інший тип документа
        mock_cursor.fetchone.return_value = (999, 2, '333/ЗМ/26', 1003, 9)
        self.assertIsNone(OriginalDocumentService('3993161126').get_spez_document_info())

        # Інший тип об'єкта
        mock_cursor.fetchone.return_value = (174, 5, '333/ЗМ/26', 1003, 9)
        self.assertIsNone(OriginalDocumentService('3993161126').get_spez_document_info())

    @patch('apps.services.services.DocumentReceiveDateService.get_receive_date', return_value=None)
    @patch.object(OriginalDocumentService, 'get_spez_document_info')
    @patch('apps.services.services.UserService.get_user_groups')
    def test_should_set_receive_date_respects_privileged_users_and_existing_date(
        self, mock_get_groups, mock_get_spez_info, mock_get_receive_date
    ):
        from apps.search.dataclasses import ApplicationDocument

        mock_get_spez_info.return_value = (4, ApplicationDocument(id_doc_cead=10, reg_number='309770/ЗМ/26'))

        # Анонімний або звичайний користувач, дати ще немає -> True
        mock_get_groups.return_value = []
        self.assertTrue(OriginalDocumentService('3993161126', user_id=None).should_set_receive_date())
        self.assertTrue(OriginalDocumentService('3993161126', user_id=10).should_set_receive_date())

        # НАЗК -> False
        mock_get_groups.return_value = ['НАЗК']
        self.assertFalse(OriginalDocumentService('3993161126', user_id=10).should_set_receive_date())

        # VIP -> False
        mock_get_groups.return_value = ['Посадовці (чиновники)']
        self.assertFalse(OriginalDocumentService('3993161126', user_id=10).should_set_receive_date())

        # Дата отримання вже встановлена -> False
        mock_get_groups.return_value = []
        mock_get_receive_date.return_value = datetime.datetime(2026, 11, 20, 12, 0)
        self.assertFalse(OriginalDocumentService('3993161126', user_id=10).should_set_receive_date())


class OriginalDocumentDownloadLogServiceTests(TestCase):
    def test_original_document_download_log_create(self):
        user = User.objects.create_user(username='loguser', password='password123')
        log = original_document_download_log_create(
            sec_code='CR1234567890',
            user_id=user.pk,
            ip_address='10.0.0.1',
            user_agent='TestBrowser',
            file_path='/media/original_documents/abc.zip',
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )
        self.assertEqual(log.sec_code, 'CR1234567890')
        self.assertEqual(log.user, user)
        self.assertEqual(log.ip_address, '10.0.0.1')
        self.assertEqual(log.user_agent, 'TestBrowser')
        self.assertEqual(log.file_path, '/media/original_documents/abc.zip')
        self.assertIsNone(log.downloaded_at)
        self.assertEqual(
            log.need_set_receive_date,
            OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )
        self.assertIn('CR1234567890', str(log))
        self.assertIn('loguser', str(log))


class GetOriginalDocumentTaskTests(TestCase):
    @patch.object(OriginalDocumentService, 'should_set_receive_date', return_value=True)
    @patch.object(OriginalDocumentService, 'create_original_document_archive')
    def test_task_creates_log_and_returns_download_view_url(
        self, mock_create_archive, mock_should_set
    ):
        mock_create_archive.return_value = '/media/original_documents/123.zip'
        user = User.objects.create_user(username='taskuser', password='password123')

        result = get_original_document(
            '3993161126',
            user_id=user.pk,
            ip='172.16.0.5',
            user_agent='TaskAgent/2.0',
        )

        self.assertEqual(OriginalDocumentDownloadLog.objects.count(), 1)
        log = OriginalDocumentDownloadLog.objects.first()
        self.assertEqual(
            result,
            f'/services/original-document/download/{log.id}/123.zip',
        )
        self.assertEqual(log.sec_code, '3993161126')
        self.assertEqual(log.user, user)
        self.assertEqual(log.ip_address, '172.16.0.5')
        self.assertEqual(log.user_agent, 'TaskAgent/2.0')
        self.assertEqual(log.file_path, '/media/original_documents/123.zip')
        self.assertIsNone(log.downloaded_at)
        self.assertEqual(
            log.need_set_receive_date,
            OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )

    @patch.object(OriginalDocumentService, 'create_original_document_archive')
    def test_task_does_not_create_log_when_not_found(self, mock_create_archive):
        mock_create_archive.return_value = ''

        result = get_original_document('CR1234567890', ip='1.1.1.1')

        self.assertEqual(result, '')
        self.assertEqual(OriginalDocumentDownloadLog.objects.count(), 0)


class DownloadOriginalDocumentArchiveViewAndSyncTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @patch('apps.services.views.set_original_document_receive_date.delay')
    def test_download_view_sets_downloaded_at_triggers_task_and_returns_x_accel_redirect(
        self, mock_task_delay
    ):
        log = original_document_download_log_create(
            sec_code='3993161126',
            file_path='/media/original_documents/test_uuid.zip',
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )
        request = self.factory.get(
            f'/services/original-document/download/{log.id}/test_uuid.zip'
        )
        response = download_original_document_archive(
            request, log_id=log.id, file_name='test_uuid.zip'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['X-Accel-Redirect'],
            '/original_documents/test_uuid.zip',
        )
        self.assertEqual(response['Content-Type'], 'application/zip')
        log.refresh_from_db()
        self.assertIsNotNone(log.downloaded_at)
        mock_task_delay.assert_called_once_with(log.id)

    def test_download_view_raises_404_on_wrong_filename(self):
        log = original_document_download_log_create(
            sec_code='3993161126',
            file_path='/media/original_documents/test_uuid.zip',
        )
        request = self.factory.get(
            f'/services/original-document/download/{log.id}/other.zip'
        )
        with self.assertRaises(Http404):
            download_original_document_archive(
                request, log_id=log.id, file_name='other.zip'
            )

    @patch('apps.services.services.DocumentReceiveDateService.set_receive_date')
    @patch.object(OriginalDocumentService, 'get_spez_document_info')
    def test_set_receive_date_service_updates_external_db_and_marks_log_updated(
        self, mock_get_spez_info, mock_set_receive_date
    ):
        from apps.search.dataclasses import ApplicationDocument

        downloaded_dt = datetime.datetime(2026, 11, 22, 10, 0, 0)
        log = original_document_download_log_create(
            sec_code='3993161126',
            file_path='/media/original_documents/test_uuid.zip',
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )
        log.downloaded_at = downloaded_dt
        log.save(update_fields=['downloaded_at'])

        mock_get_spez_info.return_value = (
            4,
            ApplicationDocument(id_doc_cead=505, reg_number='302038/ЗМ/26'),
        )

        OriginalDocumentSetReceiveDateService(log_id=log.id).execute()

        mock_set_receive_date.assert_called_once_with(downloaded_dt)
        log.refresh_from_db()
        self.assertEqual(
            log.need_set_receive_date,
            OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_UPDATED,
        )

    @patch('apps.services.management.commands.set_original_docs_receive_date.OriginalDocumentSetReceiveDateService')
    def test_management_command_processes_only_downloaded_pending_logs(
        self, mock_service_cls
    ):
        # 1. Скачаний із need_set_receive_date='yes' -> має обробитися
        log_ready = original_document_download_log_create(
            sec_code='1111111111',
            file_path='/media/original_documents/1.zip',
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )
        log_ready.downloaded_at = datetime.datetime.now()
        log_ready.save(update_fields=['downloaded_at'])

        # 2. Не скачаний (downloaded_at=None) -> має ігноруватися
        original_document_download_log_create(
            sec_code='2222222222',
            file_path='/media/original_documents/2.zip',
            need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
        )

        out = StringIO()
        call_command('set_original_docs_receive_date', stdout=out)

        mock_service_cls.assert_called_once_with(log_id=log_ready.id)
        mock_service_cls.return_value.execute.assert_called_once()
        self.assertIn('Оброблено записів: 1', out.getvalue())
