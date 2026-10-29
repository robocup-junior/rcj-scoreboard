"""Tournament-scoped team materials URLs (#402), mounted under ``/t/<slug:slug>/``.

The soccer side of the document system (``rescue.documents``): TDP, poster, video and
engineering journal per league. Rescue keeps its own ``rescue:`` names."""

from django.urls import path

from rescue import materials

app_name = "materials"

urlpatterns = [
    path("materials/", materials.MaterialsHubView.as_view(), name="hub"),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/",
        materials.MaterialConfigView.as_view(),
        name="config",
    ),
]
