"""The site Line tile library (site admins, no tournament in the URL)."""

from django.urls import path

from rescue.maps.tile_library import views

NAMESPACES = {
    "rescue_tiles": [
        path("rescue-line-tiles/", views.TileLibraryView.as_view(), name="library"),
        path("rescue-line-tiles/<int:pk>/", views.DesignEditView.as_view(), name="library_edit"),
        path(
            "rescue-line-tiles/<int:pk>/copy/", views.DesignCopyView.as_view(), name="library_copy"
        ),
    ]
}
