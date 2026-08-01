"""Root-mounted URLs for the core app."""

from django.urls import path

from core import catigoal_import_views, mail_views, shorturl, tournament_views

app_name = "core"

urlpatterns = [
    path("", tournament_views.HomeView.as_view(), name="home"),
    path(
        "tournaments/new/",
        tournament_views.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
    path(
        "tournaments/import-catigoal/",
        catigoal_import_views.CatigoalImportPreviewView.as_view(),
        name="catigoal_import",
    ),
    path(
        "tournaments/import-catigoal/confirm/",
        catigoal_import_views.CatigoalImportConfirmView.as_view(),
        name="catigoal_import_confirm",
    ),
    # --- Mail click/open tracking (public, unauthenticated) --------------
    # Not tournament-scoped (no /t/<slug>/ prefix) -- tracking_token
    # already uniquely identifies the OutboundEmail row, matching the
    # source CMS's un-slugged /mail tracking routes (migration plan §E).
    path(
        "mail/click/<str:token>/<str:link_key>/",
        mail_views.MailClickTrackingView.as_view(),
        name="mail_click",
    ),
    path(
        "mail/open/<str:token>/",
        mail_views.MailOpenTrackingView.as_view(),
        name="mail_open",
    ),
    # --- Short URL redirect service (superuser-only admin, public redirect) ---
    path("shortlinks/", shorturl.ShortLinkListView.as_view(), name="shortlink_list"),
    path("shortlinks/new/", shorturl.ShortLinkCreateView.as_view(), name="shortlink_create"),
    path(
        "shortlinks/<int:pk>/edit/",
        shorturl.ShortLinkEditView.as_view(),
        name="shortlink_edit",
    ),
    path(
        "shortlinks/<int:pk>/delete/",
        shorturl.ShortLinkDeleteView.as_view(),
        name="shortlink_delete",
    ),
    path("s/<slug:code>/", shorturl.ShortLinkRedirectView.as_view(), name="shortlink_redirect"),
]
