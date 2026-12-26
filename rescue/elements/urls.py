"""The site element library (site admins, no tournament in the URL)."""

from django.urls import path

from core.web.library_copy import LibraryCopyView
from rescue.elements import library, views

NAMESPACES = {
    "rescue_elements": [
        path("rescue-element-types/", views.LibraryView.as_view(), name="library"),
        path(
            "rescue-element-types/new/<str:league>/",
            views.LibraryEditView.as_view(),
            name="library_new",
        ),
        path(
            "rescue-element-types/<int:pk>/", views.LibraryEditView.as_view(), name="library_edit"
        ),
        path(
            "rescue-element-types/<int:pk>/copy/",
            LibraryCopyView.as_view(
                edit_route="rescue_elements:library_edit",
                rows_fn=library.site_rows,
                copy_fn=library.copy_in_library,
            ),
            name="library_copy",
        ),
    ]
}
