from django.urls import path
from . import views
from .services.email_parser import load_message, extract_metadata, EmailParseError
from .services.attachment_extractor import extract_attachments

app_name = "core"

urlpatterns = [
    path("", views.email_upload, name="email_upload"),
    path("api/upload/", views.email_upload_api, name="email_upload_api"),
    
]