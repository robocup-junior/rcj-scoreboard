"""The site Line tile library (site admins, no tournament in the URL)."""

from django.urls import path

from core.web.library_copy import LibraryCopyView
from rescue.maps.tile_library import library, views

NAMESPACES = {
    "rescue_tiles": [
        path("rescue-line-tiles/", views.TileLibraryView.as_view(), name="library"),
        path("rescue-line-tiles/pdf/", views.TileSetPdfView.as_view(), name="library_pdf"),
        path("rescue-line-tiles/new/", views.DesignNewView.as_view(), name="library_new"),
        path(
            "rescue-line-tiles/preview/", views.DesignPreviewView.as_view(), name="library_preview"
        ),
        path("rescue-line-tiles/<int:pk>/", views.DesignEditView.as_view(), name="library_edit"),
        path(
            "rescue-line-tiles/<int:pk>/copy/",
            LibraryCopyView.as_view(
                edit_route="rescue_tiles:library_edit",
                rows_fn=library.library_rows,
                copy_fn=library.copy_in_library,
            ),
            name="library_copy",
        ),
    ]
}
