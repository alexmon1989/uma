from django.core.management.base import BaseCommand

from apps.services.models import OriginalDocumentDownloadLog
from apps.services.services import OriginalDocumentSetReceiveDateService


class Command(BaseCommand):
    """Команда для повторного встановлення дат отримання оригіналів документів, скачаних за ідентифікатором."""

    help = "Встановлює дати отримання для скачаних оригіналів документів із need_set_receive_date='yes'."

    def handle(self, *args, **options):
        log_ids = list(
            OriginalDocumentDownloadLog.objects.filter(
                downloaded_at__isnull=False,
                need_set_receive_date=OriginalDocumentDownloadLog.NEED_SET_RECEIVE_DATE_YES,
            ).values_list("id", flat=True)
        )

        for log_id in log_ids:
            OriginalDocumentSetReceiveDateService(log_id=log_id).execute()

        self.stdout.write(
            self.style.SUCCESS(f"Оброблено записів: {len(log_ids)}")
        )
