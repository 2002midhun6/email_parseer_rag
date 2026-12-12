from django.conf import settings
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("", include("core.urls")),
]
if settings.EXTRA_PAGES_ENABLED:                 # admin is hidden on the public (Upload + Ask) setup
    urlpatterns.insert(0, path("admin/", admin.site.urls))
