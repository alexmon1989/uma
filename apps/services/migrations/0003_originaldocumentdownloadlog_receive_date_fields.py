from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("services", "0002_originaldocumentdownloadlog"),
    ]

    operations = [
        migrations.AddField(
            model_name="originaldocumentdownloadlog",
            name="downloaded_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name="Дата фактичного скачування",
            ),
        ),
        migrations.AddField(
            model_name="originaldocumentdownloadlog",
            name="need_set_receive_date",
            field=models.CharField(
                choices=[("no", "No"), ("yes", "Yes"), ("updated", "Updated")],
                default="no",
                max_length=10,
                verbose_name="Необхідність встановлення дати отримання",
            ),
        ),
    ]
