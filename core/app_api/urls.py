"""Routes of the RefMate app, under ``/api/v1/app/``."""

from django.urls import path

from core.app_api import views

app_name = "app_api"

urlpatterns = [
    path("session/", views.session, name="session"),
    path("devices/", views.device_list, name="devices"),
    path("device/", views.device, name="device"),
    path("calendar/", views.calendar, name="calendar"),
]
