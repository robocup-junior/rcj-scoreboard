"""The site library of Rescue rule sets (site admins, no tournament in the URL)."""

from django.urls import path

from core.web.library_copy import LibraryCopyView
from rescue.rules import library, views

NAMESPACES = {
    "rescue_rules": [
        path("rescue-rule-sets/", views.LibraryView.as_view(), name="library"),
        path("rescue-rule-sets/<int:pk>/", views.LibraryEditView.as_view(), name="library_edit"),
        path(
            "rescue-rule-sets/<int:pk>/copy/",
            LibraryCopyView.as_view(
                edit_route="rescue_rules:library_edit",
                rows_fn=library.library_rows,
                copy_fn=library.copy_in_library,
            ),
            name="library_copy",
        ),
    ]
}
