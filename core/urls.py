from django.urls import path
from . import views

app_name = "core"

urlpatterns = [
    path("", views.email_upload, name="email_upload"),
    path("api/upload/", views.email_upload_api, name="email_upload_api"),
    path("emails/<uuid:email_id>/", views.email_details, name="email_details"),
    path("emails/<uuid:email_id>/security/", views.security_report, name="security_report"),
    path("emails/<uuid:email_id>/ask/", views.ask_page, name="ask_page"),
    path("api/emails/<uuid:email_id>/ask/", views.ask_api, name="ask_api"),
    path("api/emails/<uuid:email_id>/index-status/", views.index_status_api, name="index_status_api"),
]
