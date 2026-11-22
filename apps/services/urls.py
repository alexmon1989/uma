from django.urls import path
from .views import (
    original_document,
    generate_original_document,
    download_original_document_archive,
    api_description,
)

app_name = 'services'
urlpatterns = [
    path('original-document/', original_document, name="original_document"),
    path('original-document/create-task/', generate_original_document, name="generate_original_document"),
    path(
        'original-document/download/<int:log_id>/<str:file_name>',
        download_original_document_archive,
        name="download_original_document_archive",
    ),
    path('api-description/', api_description, name="api_description"),
]
