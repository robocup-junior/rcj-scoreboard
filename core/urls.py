"""Root-mounted URLs for the core app."""

from django.urls import path

from core import shorturl
from core.backups import views as backup_views
from core.ical import views as ical_views
from core.mail import views as mail_views
from core.notifications import views as notification_views
from core.notifications.sending_views import MailSendingView
from core.views import changelog, home, join, onsite, organizer_request, sport, tournament
from core.web.routes import route
from soccer.views import catigoal_import

app_name = "core"

urlpatterns = [
    # Bearer-token iCal feed: the 43-character token is the whole credential.
    path("ical/<str:token>.ics", ical_views.feed, name="ical_feed"),
    route("", home.HomeView, "home"),
    route("whats-new/", changelog.WhatsNewView, "whats_new"),
    route("join/", join.JoinCodeEntryView, "join"),
    route("join/<str:code>/", join.JoinView, "join_code"),
    route("tournaments/new/", tournament.TournamentCreateView, "tournament_create"),
    route(
        "tournaments/request/",
        organizer_request.OrganizerRequestCreateView,
        "organizer_request_create",
    ),
    route(
        "tournaments/requests/",
        organizer_request.OrganizerRequestListView,
        "organizer_request_list",
    ),
    route(
        "tournaments/requests/<int:pk>/",
        organizer_request.OrganizerRequestReviewView,
        "organizer_request_review",
    ),
    route(
        "tournaments/import-catigoal/", catigoal_import.CatigoalImportPreviewView, "catigoal_import"
    ),
    route(
        "tournaments/import-catigoal/confirm/",
        catigoal_import.CatigoalImportConfirmView,
        "catigoal_import_confirm",
    ),
    # The sidebar's sport groups, in the order the user dragged them (any tournament).
    route("nav/sport-order/", sport.SportOrderView, "sport_order"),
    # --- Mail click/open tracking (public, unauthenticated) --------------
    # No /t/<slug>/ prefix: the token alone identifies the OutboundEmail row.
    route("mail/click/<str:token>/<str:link_key>/", mail_views.MailClickTrackingView, "mail_click"),
    route("mail/open/<str:token>/", mail_views.MailOpenTrackingView, "mail_open"),
    # --- Notification manage link (token-gated; also the RFC 8058 one-click unsubscribe) ---
    route("notify/<str:token>/", notification_views.NotifyManageView, "notify_manage"),
    route("notify/confirm/<str:token>/", notification_views.NotifyConfirmView, "notify_confirm"),
    route("notify/follow/<str:token>/", notification_views.NotifyFollowManageView, "notify_follow"),
    # --- Database backups (superuser-only) ---
    route("backups/", backup_views.BackupStatusView, "backup_status"),
    route("backups/start/", backup_views.BackupStartView, "backup_start"),
    # The site's default check-in points, copied by each tournament that turns check-in on.
    route("checkin-points/", onsite.SiteCheckinPointsView, "checkin_points"),
    # The scheduler's last run, the sending switch and "Run now" (site admins).
    route("mail-sending/", MailSendingView, "mail_sending"),
    # --- Short URL redirect service (superuser-only admin, public redirect) ---
    route("shortlinks/", shorturl.ShortLinkListView, "shortlink_list"),
    route("shortlinks/new/", shorturl.ShortLinkEditView, "shortlink_create"),
    route("shortlinks/<int:pk>/edit/", shorturl.ShortLinkEditView, "shortlink_edit"),
    route("shortlinks/<int:pk>/delete/", shorturl.ShortLinkDeleteView, "shortlink_delete"),
    route("shortlinks/<int:pk>/qr.<str:fmt>", shorturl.ShortLinkQrView, "shortlink_qr"),
    route("s/<slug:code>/", shorturl.ShortLinkRedirectView, "shortlink_redirect"),
]
