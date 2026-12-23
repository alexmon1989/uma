from django.urls import path
from .views import ContactView, send_contact_message

app_name = 'contacts'
urlpatterns = [
    path('', ContactView.as_view(), name="contacts"),
    path('send/', send_contact_message, name="send"),
]
