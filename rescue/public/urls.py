"""The public map builders (no login, no tournament in the URL, nothing stored)."""

from django.urls import path

from rescue.public import views

NAMESPACES = {
    "rescue_public": [
        path("service/", views.HomeView.as_view(), name="home"),
        path("service/line/", views.BuilderView.as_view(kind="line"), name="line"),
        path("service/maze/", views.BuilderView.as_view(kind="maze"), name="maze"),
        path("service/cards/", views.CardsView.as_view(), name="cards"),
        path("service/check/", views.CheckView.as_view(), name="check"),
        path("service/png/", views.PngView.as_view(), name="png"),
        path("service/targets-pdf/", views.TargetsPdfView.as_view(), name="targets_pdf"),
    ]
}
