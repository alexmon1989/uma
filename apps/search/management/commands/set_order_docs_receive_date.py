from django.core.management.base import BaseCommand

from apps.search.models import OrderDocument, OrderService
from apps.search.services.doc_download import DocumentSetReceiveDateService


class Command(BaseCommand):
    """Команда для повторного встановлення дат отримання документів у скачаних замовленнях."""

    help = "Встановлює дати отримання для скачаних замовлень, у яких залишилися документи з need_set_receive_date='yes'."

    def handle(self, *args, **options):
        order_ids = list(
            OrderService.objects.filter(
                downloaded_at__isnull=False,
                orderdocument__need_set_receive_date=OrderDocument.NEED_SET_RECEIVE_DATE_YES,
            )
            .values_list("id", flat=True)
            .distinct()
        )

        for order_id in order_ids:
            DocumentSetReceiveDateService(order_id=order_id).execute()

        self.stdout.write(
            self.style.SUCCESS(f"Оброблено замовлень: {len(order_ids)}")
        )
