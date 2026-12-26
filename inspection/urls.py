"""Inspection URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from inspection import checklist_views, hub, photo_views, setup_views, site_views, team_views

#: The hub and its tabs, mounted under ``/t/<slug:slug>/`` for every sport (``?sport=``).
tournament_urls = [
    path("inspection/", hub.HubView.as_view(), name="hub"),
    path("inspection/checklists/", checklist_views.ChecklistListView.as_view(), name="checklists"),
    path(
        "inspection/checklists/<int:pk>/",
        checklist_views.ChecklistEditView.as_view(),
        name="checklist_edit",
    ),
    path("inspection/setup/", setup_views.InspectionSetupView.as_view(), name="setup"),
    # The team page: robots, photos, history and the form, for every sport.
    path("inspection/teams/<int:team_pk>/", team_views.TeamView.as_view(), name="team"),
    path(
        "inspection/teams/<int:team_pk>/clear/",
        team_views.RobotClearView.as_view(),
        name="robot_clear",
    ),
    path(
        "inspection/teams/<int:team_pk>/rename/",
        team_views.RobotRenameView.as_view(),
        name="robot_rename",
    ),
    path(
        "inspection/teams/<int:team_pk>/photos/",
        photo_views.PhotoUploadView.as_view(),
        name="photo_upload",
    ),
    path(
        "inspection/teams/<int:team_pk>/photos/<int:photo_pk>/image/",
        photo_views.PhotoServeView.as_view(),
        name="photo_image",
    ),
    path(
        "inspection/teams/<int:team_pk>/photos/<int:photo_pk>/delete/",
        photo_views.PhotoDeleteView.as_view(),
        name="photo_delete",
    ),
]

#: The site checklist library: no tournament in the URL, site admins only.
site_urls = [
    path("inspection-checklists/", site_views.LibraryView.as_view(), name="library"),
    path(
        "inspection-checklists/<int:pk>/",
        site_views.LibraryEditView.as_view(),
        name="library_edit",
    ),
    path(
        "inspection-checklists/<int:pk>/delete/",
        site_views.LibraryDeleteView.as_view(),
        name="library_delete",
    ),
    path(
        "inspection-checklists/<int:pk>/copy/",
        site_views.LibraryCopyRowView.as_view(),
        name="library_copy",
    ),
]

NAMESPACES = {"inspection": [path("t/<slug:slug>/", include(tournament_urls)), *site_urls]}
