"""Inspection URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from inspection import checklist_views, hub, setup_views, site_views

#: The hub and its tabs, mounted under ``/t/<slug:slug>/`` for every sport (``?sport=``).
tournament_urls = [
    path("inspection/", hub.HubView.as_view(), name="hub"),
    path("inspection/checklists/", checklist_views.ChecklistListView.as_view(), name="checklists"),
    path(
        "inspection/checklists/new/<str:kind>/",
        checklist_views.ChecklistCreateView.as_view(),
        name="checklist_new",
    ),
    path(
        "inspection/checklists/<int:pk>/",
        checklist_views.ChecklistEditView.as_view(),
        name="checklist_edit",
    ),
    path(
        "inspection/checklists/<int:pk>/copy/",
        checklist_views.ChecklistCopyView.as_view(),
        name="checklist_copy",
    ),
    path(
        "inspection/checklists/<int:pk>/delete/",
        checklist_views.ChecklistDeleteView.as_view(),
        name="checklist_delete",
    ),
    path("inspection/setup/", setup_views.InspectionSetupView.as_view(), name="setup"),
]

#: The site checklist library: no tournament in the URL, site admins only.
site_urls = [
    path("inspection-checklists/", site_views.LibraryView.as_view(), name="library"),
    path(
        "inspection-checklists/<int:pk>/",
        site_views.LibraryEditView.as_view(),
        name="library_edit",
    ),
]

NAMESPACES = {"inspection": [path("t/<slug:slug>/", include(tournament_urls)), *site_urls]}
