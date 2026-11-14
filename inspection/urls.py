"""Inspection URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import path

from inspection import site_views

#: The site checklist library: no tournament in the URL, site admins only.
site_urls = [
    path("inspection-checklists/", site_views.LibraryView.as_view(), name="library"),
    path(
        "inspection-checklists/<int:pk>/",
        site_views.LibraryEditView.as_view(),
        name="library_edit",
    ),
]

NAMESPACES = {"inspection": site_urls}
