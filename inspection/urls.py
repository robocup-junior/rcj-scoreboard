"""Inspection URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from core.web.routes import route
from inspection import checklist_views, hub, photo_views, setup_views, site_views, team_views

#: The hub and its tabs, mounted under ``/t/<slug:slug>/`` for every sport (``?sport=``).
tournament_urls = [
    route("inspection/", hub.HubView, "hub"),
    route("inspection/checklists/", checklist_views.ChecklistListView, "checklists"),
    route("inspection/checklists/<int:pk>/", checklist_views.ChecklistEditView, "checklist_edit"),
    route("inspection/setup/", setup_views.InspectionSetupView, "setup"),
    # The team page: robots, photos, history and the form, for every sport.
    route("inspection/teams/<int:team_pk>/", team_views.TeamView, "team"),
    route("inspection/teams/<int:team_pk>/clear/", team_views.RobotClearView, "robot_clear"),
    route("inspection/teams/<int:team_pk>/rename/", team_views.RobotRenameView, "robot_rename"),
    route("inspection/teams/<int:team_pk>/photos/", photo_views.PhotoUploadView, "photo_upload"),
    route(
        "inspection/teams/<int:team_pk>/photos/<int:photo_pk>/image/",
        photo_views.PhotoServeView,
        "photo_image",
    ),
    route(
        "inspection/teams/<int:team_pk>/photos/<int:photo_pk>/delete/",
        photo_views.PhotoDeleteView,
        "photo_delete",
    ),
]

#: The site checklist library: no tournament in the URL, site admins only.
site_urls = [
    route("inspection-checklists/", site_views.LibraryView, "library"),
    route("inspection-checklists/<int:pk>/", site_views.LibraryEditView, "library_edit"),
    route("inspection-checklists/<int:pk>/delete/", site_views.LibraryDeleteView, "library_delete"),
    route("inspection-checklists/<int:pk>/copy/", site_views.LibraryCopyRowView, "library_copy"),
]

NAMESPACES = {"inspection": [path("t/<slug:slug>/", include(tournament_urls)), *site_urls]}
