"""Root-mounted URLs for the core app."""

from django.urls import path

from core import shorturl
from core.backups import views as backup_views
from core.enquiries import site_views as enquiry_site_views
from core.enquiries.public_views import ContactView
from core.i18n import views as language_views
from core.ical import views as ical_views
from core.mail import views as mail_views
from core.notifications import views as notification_views
from core.notifications.sending_views import MailSendingView
from core.views import (
    apply_confirm,
    catigoal_import,
    changelog,
    join,
    onsite,
    organizer_request,
    past_tournaments,
    referee,
    sport,
    tournament,
    volunteer_list,
)
from core.views.profile import ProfileView
from core.views.site_tasks import AcknowledgeSiteTaskView, SiteTaskUndoView
from core.views.todo_settings import SiteTodoSettingsView

app_name = "core"

urlpatterns = [
    # Bearer-token iCal feed (#411): the 43-character token is the whole credential.
    path("ical/<str:token>.ics", ical_views.feed, name="ical_feed"),
    path("", tournament.HomeView.as_view(), name="home"),
    # Where the referee app starts: the signed-in referee's My schedule.
    path("app/", referee.AppStartView.as_view(), name="app_start"),
    path("whats-new/", changelog.WhatsNewView.as_view(), name="whats_new"),
    path("volunteer/", volunteer_list.VolunteerListView.as_view(), name="volunteer_list"),
    path("join/", join.JoinCodeEntryView.as_view(), name="join"),
    path("join/<str:code>/", join.JoinView.as_view(), name="join_code"),
    # An application sent without signing in: "Check your email", and the mailed link.
    path("apply/sent/", apply_confirm.apply_sent, name="apply_sent"),
    path("apply/confirm/", apply_confirm.apply_confirm, name="apply_confirm"),
    path(
        "tournaments/new/",
        tournament.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
    path(
        "tournaments/request/",
        organizer_request.OrganizerRequestCreateView.as_view(),
        name="organizer_request_create",
    ),
    path(
        "tournaments/requests/",
        organizer_request.OrganizerRequestListView.as_view(),
        name="organizer_request_list",
    ),
    path(
        "tournaments/requests/<int:pk>/",
        organizer_request.OrganizerRequestReviewView.as_view(),
        name="organizer_request_review",
    ),
    path(
        "tournaments/import-catigoal/",
        catigoal_import.CatigoalImportPreviewView.as_view(),
        name="catigoal_import",
    ),
    path(
        "tournaments/import-catigoal/confirm/",
        catigoal_import.CatigoalImportConfirmView.as_view(),
        name="catigoal_import_confirm",
    ),
    # The language menu, and the texts scripts show in the chosen language.
    path("language/", language_views.set_language, name="set_language"),
    path(
        "language/<str:language>/<str:version>.js",
        language_views.ScriptCatalog.as_view(),
        name="script_catalog",
    ),
    # The sidebar's sport groups, in the order the user dragged them (any tournament).
    path("nav/sport-order/", sport.SportOrderView.as_view(), name="sport_order"),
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
    # --- Notification manage link (token-gated; also the RFC 8058 one-click unsubscribe) ---
    path(
        "notify/<str:token>/", notification_views.NotifyManageView.as_view(), name="notify_manage"
    ),
    path(
        "notify/confirm/<str:token>/",
        notification_views.NotifyConfirmView.as_view(),
        name="notify_confirm",
    ),
    path(
        "notify/follow/<str:token>/",
        notification_views.NotifyFollowManageView.as_view(),
        name="notify_follow",
    ),
    # --- Database backups (superuser-only) ---
    path("backups/", backup_views.BackupStatusView.as_view(), name="backup_status"),
    path("backups/start/", backup_views.BackupStartView.as_view(), name="backup_start"),
    # The start page's site tasks: acknowledge one, or undo that (site admins).
    path("site-tasks/ack/", AcknowledgeSiteTaskView.as_view(), name="site_task_ack"),
    path("site-tasks/undo/", SiteTaskUndoView.as_view(), name="site_task_undo"),
    # The site's default check-in points, copied by each tournament that turns check-in on.
    path("checkin-points/", onsite.SiteCheckinPointsView.as_view(), name="checkin_points"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("contact/", ContactView.as_view(), name="contact"),
    # Questions sent there without a tournament (site admins).
    path("questions/", enquiry_site_views.QuestionListView.as_view(), name="question_list"),
    path(
        "questions/<int:pk>/",
        enquiry_site_views.QuestionDetailView.as_view(),
        name="question_detail",
    ),
    # The scheduler's last run, the sending switch and "Run now" (site admins).
    path("to-do-settings/", SiteTodoSettingsView.as_view(), name="todo_settings"),
    path("mail-sending/", MailSendingView.as_view(), name="mail_sending"),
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
    path(
        "shortlinks/<int:pk>/qr.<str:fmt>", shorturl.ShortLinkQrView.as_view(), name="shortlink_qr"
    ),
    # The RoboCup tournaments volunteers can say they have been to (site admins).
    path(
        "past-tournaments/",
        past_tournaments.PastTournamentListView.as_view(),
        name="past_tournament_list",
    ),
    path(
        "past-tournaments/new/",
        past_tournaments.PastTournamentCreateView.as_view(),
        name="past_tournament_create",
    ),
    path(
        "past-tournaments/<int:pk>/edit/",
        past_tournaments.PastTournamentEditView.as_view(),
        name="past_tournament_edit",
    ),
    path(
        "past-tournaments/<int:pk>/delete/",
        past_tournaments.PastTournamentDeleteView.as_view(),
        name="past_tournament_delete",
    ),
    path("s/<slug:code>/", shorturl.ShortLinkRedirectView.as_view(), name="shortlink_redirect"),
]
