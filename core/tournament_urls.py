"""Tournament-scoped routes under /t/<slug>/ (namespace ``tournament``)."""

from django.urls import include, path

from core import mail_views
from core.ical import views as ical_views
from core.notifications import views as notification_views
from core.views import (
    activity,
    audience,
    calendar,
    calendar_api,
    catigoal_import,
    field,
    join,
    league,
    outgoing_mails,
    publish_popup,
    referee,
    referee_calendar,
    referee_import,
    setup_breaks,
    setup_inspection,
    setup_wizard,
    staff,
    stage,
    stage_entry,
    stage_series,
    team,
    team_event,
    team_event_people,
    team_import,
    todo,
    tournament,
    volunteer,
    volunteer_peers,
    volunteer_request,
)
from core.views import (
    field_hours as field_hours_views,
)
from soccer.views import autoplace, fixtures, swiss

app_name = "tournament"

entry_patterns = [
    path("", stage_entry.StageEntryListView.as_view(), name="entry_list"),
    path("new/", stage_entry.StageEntryCreateView.as_view(), name="entry_create"),
    path(
        "populate-from-source/",
        stage_entry.StageEntryResetToSourceView.as_view(),
        name="entry_populate_from_source",
    ),
    path("save/", stage_entry.StageEntryBulkUpdateView.as_view(), name="entry_bulk_update"),
    path("<int:eid>/delete/", stage_entry.StageEntryDeleteView.as_view(), name="entry_delete"),
    path(
        "<int:eid>/withdraw/", stage_entry.StageEntryWithdrawView.as_view(), name="entry_withdraw"
    ),
    path(
        "<int:eid>/activate/", stage_entry.StageEntryActivateView.as_view(), name="entry_activate"
    ),
]

stage_patterns = [
    path("edit/", stage.StageUpdateView.as_view(), name="stage_edit"),
    path("delete/", stage.StageDeleteView.as_view(), name="stage_delete"),
    path("next/new/", stage.StageCreateNextView.as_view(), name="stage_create_next"),
    path("entries/", include(entry_patterns)),
    path("unfreeze/", stage_entry.StageUnfreezeView.as_view(), name="stage_unfreeze"),
    path(
        "fixtures/checks/",
        stage_entry.StageContinueChecksView.as_view(),
        name="stage_continue_checks",
    ),
    path(
        "fixtures/new/",
        fixtures.StageGenerateFixturesView.as_view(),
        name="stage_generate_fixtures_confirm",
    ),
    path(
        "fixtures/plan/",
        fixtures.StagePlanFixturesView.as_view(),
        name="stage_plan_fixtures_confirm",
    ),
    path("rounds/next/", swiss.StageNextRoundView.as_view(), name="stage_next_round"),
    path(
        "rounds/next/confirm/",
        swiss.StageNextRoundView.as_view(),
        name="stage_next_round_confirm",
    ),
    path("autoplace/new/", autoplace.StageAutoplaceView.as_view(), name="stage_autoplace_confirm"),
    path(
        "autoplace/report/",
        autoplace.StageAutoplaceReportView.as_view(),
        name="stage_autoplace_report",
    ),
]

field_patterns = [
    path("", field.FieldListView.as_view(), name="field_list"),
    path("new/", field.FieldCreateView.as_view(), name="field_create"),
    path(
        "fill-availability/",
        field.FieldFillAvailabilityView.as_view(),
        name="field_fill_availability",
    ),
    path("<int:pk>/", field.FieldDetailView.as_view(), name="field_detail"),
    path("<int:pk>/edit/", field.FieldUpdateView.as_view(), name="field_edit"),
    path("<int:pk>/delete/", field.FieldDeleteView.as_view(), name="field_delete"),
    path(
        "<int:pk>/availability/new/",
        field.AvailabilityCreateView.as_view(),
        name="availability_create",
    ),
    path(
        "<int:pk>/availability/<int:aid>/edit/",
        field.AvailabilityUpdateView.as_view(),
        name="availability_edit",
    ),
    path(
        "<int:pk>/availability/<int:aid>/delete/",
        field.AvailabilityDeleteView.as_view(),
        name="availability_delete",
    ),
]

# Every field of the tournament, not one league's (the league's own pages are above).
tournament_field_patterns = [
    path("", field.TournamentFieldListView.as_view(), name="field_list_all"),
    path("new/", field.TournamentFieldCreateView.as_view(), name="field_create_all"),
    path("names/", field.TournamentFieldNamesView.as_view(), name="field_names_all"),
    path("<int:pk>/", field.TournamentFieldDetailView.as_view(), name="field_detail_all"),
    path("<int:pk>/edit/", field.TournamentFieldUpdateView.as_view(), name="field_edit_all"),
    path("<int:pk>/delete/", field.TournamentFieldDeleteView.as_view(), name="field_delete_all"),
    path(
        "<int:pk>/availability/new/",
        field.TournamentAvailabilityCreateView.as_view(),
        name="field_availability_create_all",
    ),
    path(
        "<int:pk>/availability/<int:aid>/edit/",
        field.TournamentAvailabilityUpdateView.as_view(),
        name="field_availability_edit_all",
    ),
    path(
        "<int:pk>/availability/<int:aid>/delete/",
        field.TournamentAvailabilityDeleteView.as_view(),
        name="field_availability_delete_all",
    ),
]

league_patterns = [
    path("", league.LeagueDetailView.as_view(), name="league_detail"),
    path("edit/", league.LeagueUpdateView.as_view(), name="league_edit"),
    path("delete/", league.LeagueDeleteView.as_view(), name="league_delete"),
    path("stages/new/", stage.StageCreateView.as_view(), name="stage_create"),
    path("stages/reorder/", stage.StageReorderView.as_view(), name="stage_reorder"),
    path(
        "stages/suggested/apply/",
        stage.StageApplySuggestionView.as_view(),
        name="stage_apply_suggestion",
    ),
    path("stages/<int:pk>/", include(stage_patterns)),
    path("teams/", team.TeamListView.as_view(), name="team_list"),
    path("teams/<int:team_pk>/schedule/", team.TeamScheduleView.as_view(), name="team_schedule"),
    path(
        "teams/<int:team_pk>/follow/",
        notification_views.TeamFollowView.as_view(),
        name="team_follow",
    ),
    path("teams/new/", team.TeamCreateView.as_view(), name="team_create"),
    path("teams/<int:pk>/edit/", team.TeamUpdateView.as_view(), name="team_edit"),
    path("teams/<int:pk>/delete/", team.TeamDeleteView.as_view(), name="team_delete"),
    path("teams/<int:pk>/reminders/", team.TeamRemindersView.as_view(), name="team_reminders"),
    path("teams/import/", team_import.TeamImportUploadView.as_view(), name="team_import"),
    path(
        "teams/import/example/",
        team_import.TeamImportExampleView.as_view(),
        name="team_import_example",
    ),
    path(
        "teams/import/template.csv",
        team_import.TeamImportTemplateView.as_view(),
        name="team_import_template",
    ),
    path(
        "teams/import/confirm/",
        team_import.TeamImportConfirmView.as_view(),
        name="team_import_confirm",
    ),
    path("fields/", include(field_patterns)),
]

referee_patterns = [
    path("", referee.RefereeListView.as_view(), name="referee_list"),
    path("new/", referee.RefereeCreateView.as_view(), name="referee_create"),
    path(
        "planning-settings/",
        referee.RefereePlanSettingsView.as_view(),
        name="referee_plan_settings",
    ),
    path("join-links/", join.JoinLinkActionView.as_view(), name="join_link_create"),
    path("join-links/<int:pk>/", join.JoinLinkActionView.as_view(), name="join_link_action"),
    path(
        "requests/<int:pk>/",
        volunteer_request.VolunteerRequestDecideView.as_view(),
        name="volunteer_request_decide",
    ),
    path("import/", referee_import.RefereeImportUploadView.as_view(), name="referee_import"),
    path(
        "import/template.csv",
        referee_import.RefereeImportTemplateView.as_view(),
        name="referee_import_template",
    ),
    path(
        "import/confirm/",
        referee_import.RefereeImportConfirmView.as_view(),
        name="referee_import_confirm",
    ),
    path("<int:pk>/", referee.RefereeDetailView.as_view(), name="referee_detail"),
    path("<int:pk>/matches/", referee.RefereeMatchesView.as_view(), name="referee_matches"),
    path("<int:pk>/edit/", referee.RefereeUpdateView.as_view(), name="referee_edit"),
    path(
        "<int:pk>/past-events/",
        referee.RefereePastEventsView.as_view(),
        name="referee_past_events",
    ),
    path("<int:pk>/delete/", referee.RefereeDeleteView.as_view(), name="referee_delete"),
    path(
        "<int:pk>/conflicts/new/",
        referee.RefereeConflictCreateView.as_view(),
        name="referee_conflict_create",
    ),
    path(
        "<int:pk>/conflicts/<int:cid>/reason/",
        referee.RefereeConflictReasonView.as_view(),
        name="referee_conflict_reason",
    ),
    path(
        "<int:pk>/conflicts/<int:cid>/delete/",
        referee.RefereeConflictDeleteView.as_view(),
        name="referee_conflict_delete",
    ),
]

volunteer_patterns = [
    path("", volunteer.VolunteerListView.as_view(), name="volunteer_list"),
    path("new/", volunteer.VolunteerCreateView.as_view(), name="volunteer_create"),
    path("<int:pk>/edit/", volunteer.VolunteerUpdateView.as_view(), name="volunteer_edit"),
    path("<int:pk>/delete/", volunteer.VolunteerDeleteView.as_view(), name="volunteer_delete"),
    path("import/", volunteer.VolunteerImportUploadView.as_view(), name="volunteer_import"),
    path(
        "import/confirm/",
        volunteer.VolunteerImportConfirmView.as_view(),
        name="volunteer_import_confirm",
    ),
    path("setup/", volunteer.VolunteerSetupView.as_view(), name="volunteer_setup"),
    path(
        "assign/inline/",
        volunteer.VolunteerInlineAssignView.as_view(),
        name="volunteer_inline_assign",
    ),
    path(
        "import/template.csv",
        volunteer.VolunteerImportTemplateView.as_view(),
        name="volunteer_import_template",
    ),
    path(
        "setup/roles/new/",
        volunteer.VolunteerRoleCreateView.as_view(),
        name="volunteer_role_create",
    ),
    path(
        "setup/roles/<int:pk>/edit/",
        volunteer.VolunteerRoleUpdateView.as_view(),
        name="volunteer_role_edit",
    ),
    path(
        "setup/roles/<int:pk>/delete/",
        volunteer.VolunteerRoleDeleteView.as_view(),
        name="volunteer_role_delete",
    ),
    path(
        "setup/events/new/",
        volunteer.VolunteerEventCreateView.as_view(),
        name="volunteer_event_create",
    ),
    path(
        "setup/events/<int:pk>/edit/",
        volunteer.VolunteerEventUpdateView.as_view(),
        name="volunteer_event_edit",
    ),
    path(
        "setup/events/<int:pk>/delete/",
        volunteer.VolunteerEventDeleteView.as_view(),
        name="volunteer_event_delete",
    ),
]

urlpatterns = [
    path("", tournament.TournamentDashboardView.as_view(), name="dashboard"),
    path("edit/", tournament.TournamentUpdateView.as_view(), name="edit"),
    path("schedule/edit/", tournament.ScheduleSettingsView.as_view(), name="schedule_settings"),
    path("setup/", setup_wizard.SetupOverviewView.as_view(), name="setup"),
    path("setup/move/", setup_wizard.SetupMoveView.as_view(), name="setup_move"),
    path(
        "setup/inspection/", setup_inspection.SetupInspectionView.as_view(), name="setup_inspection"
    ),
    path("setup/breaks/add/", setup_breaks.SetupBreaksAddView.as_view(), name="setup_breaks_add"),
    # The addresses of the old wizard's pages, now steps inside the normal pages.
    path("setup/leagues/", setup_wizard.SetupLeaguesRedirect.as_view(), name="setup_leagues"),
    path("setup/days/", setup_wizard.SetupDaysRedirect.as_view(), name="setup_days"),
    path("setup/venue/", setup_wizard.SetupVenueRedirect.as_view(), name="setup_venue"),
    path("setup/plans/", setup_wizard.SetupPlansRedirect.as_view(), name="setup_plans"),
    path("setup/people/", setup_wizard.SetupPeopleRedirect.as_view(), name="setup_people"),
    path("setup/review/", setup_wizard.SetupOverviewView.as_view(), name="setup_review"),
    path("visibility/", tournament.TournamentVisibilityView.as_view(), name="visibility"),
    path(
        "setup-checklist/",
        tournament.SetupChecklistToggleView.as_view(),
        name="setup_checklist_toggle",
    ),
    path("delete/", tournament.TournamentDeleteView.as_view(), name="delete"),
    path("archive/", tournament.TournamentArchiveView.as_view(), name="archive"),
    path(
        "refresh-catigoal/",
        catigoal_import.CatigoalRefreshView.as_view(),
        name="catigoal_refresh",
    ),
    path("todo/dismiss/", todo.TodoDismissView.as_view(), name="todo_dismiss"),
    path("todo/restore/", todo.TodoRestoreView.as_view(), name="todo_restore"),
    path("leagues/", league.LeagueListView.as_view(), name="league_list"),
    path("stage-series/", stage_series.StageSeriesView.as_view(), name="stage_series"),
    path("leagues/new/", league.LeagueCreateView.as_view(), name="league_create"),
    path("leagues/select/", league.LeagueSelectView.as_view(), name="league_select"),
    path("leagues/reorder/", league.LeagueReorderView.as_view(), name="league_reorder"),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    path("calendar/", calendar.CalendarView.as_view(), name="calendar"),
    path("calendar/paint/", calendar.CalendarPaintView.as_view(), name="calendar_paint"),
    path(
        "calendar/referees/",
        referee_calendar.RefereeCalendarView.as_view(),
        name="calendar_referees",
    ),
    path(
        "calendar/referees/paint/",
        referee_calendar.RefereePaintView.as_view(),
        name="calendar_referees_paint",
    ),
    path("calendar/data/", calendar_api.CalendarDataView.as_view(), name="calendar_data"),
    path("calendar/marks/", calendar_api.CalendarMarksView.as_view(), name="calendar_marks"),
    path("calendar/move/", calendar_api.CalendarMoveView.as_view(), name="calendar_move"),
    path("calendar/swap/", calendar_api.CalendarSwapView.as_view(), name="calendar_swap"),
    path(
        "calendar/move-column/",
        calendar_api.CalendarMoveColumnView.as_view(),
        name="calendar_move_column",
    ),
    path("calendar/shift/", calendar_api.CalendarShiftView.as_view(), name="calendar_shift"),
    path("calendar/unplace/", calendar_api.CalendarUnplaceView.as_view(), name="calendar_unplace"),
    path("calendar/publish/", calendar_api.CalendarPublishView.as_view(), name="calendar_publish"),
    path(
        "calendar/publish/preview/",
        publish_popup.CalendarPublishPreviewView.as_view(),
        name="calendar_publish_preview",
    ),
    path(
        "calendar/event-move/",
        calendar_api.CalendarEventMoveView.as_view(),
        name="calendar_event_move",
    ),
    path("calendar/events/plan/", calendar_api.EventPlanView.as_view(), name="event_plan"),
    path(
        "calendar/events/probe/",
        calendar_api.EventProbeMarksView.as_view(),
        name="event_probe",
    ),
    path(
        "calendar/reminders/",
        calendar_api.CalendarRemindersView.as_view(),
        name="calendar_reminders",
    ),
    path("audience/preview/", audience.AudiencePreviewView.as_view(), name="audience_preview"),
    path("calendar/links/", ical_views.ICalLinksView.as_view(), name="ical_links"),
    path("calendar/links/new/", ical_views.ICalLinkCreateView.as_view(), name="ical_link_create"),
    path(
        "calendar/links/<int:pk>/rotate/",
        ical_views.ICalLinkRotateView.as_view(),
        name="ical_link_rotate",
    ),
    path(
        "calendar/links/<int:pk>/revoke/",
        ical_views.ICalLinkRevokeView.as_view(),
        name="ical_link_revoke",
    ),
    path(
        "event-categories/",
        team_event.EventCategoriesView.as_view(),
        name="event_categories",
    ),
    path(
        "event-categories/<int:pk>/delete/",
        team_event.EventCategoryDeleteView.as_view(),
        name="event_category_delete",
    ),
    path("team-events/", team_event.TeamEventListView.as_view(), name="team_event_list"),
    path("team-events/new/", team_event.TeamEventCreateView.as_view(), name="team_event_create"),
    path(
        "team-events/publish/",
        team_event.TeamEventPublishView.as_view(),
        name="team_event_publish",
    ),
    path(
        "team-events/<int:pk>/discard/",
        team_event.TeamEventDiscardView.as_view(),
        name="team_event_discard",
    ),
    path(
        "team-events/<int:pk>/edit/",
        team_event.TeamEventUpdateView.as_view(),
        name="team_event_edit",
    ),
    path(
        "team-events/<int:pk>/cancel/",
        team_event.TeamEventCancelView.as_view(),
        name="team_event_cancel",
    ),
    path(
        "team-events/<int:pk>/delete/",
        team_event.TeamEventDeleteView.as_view(),
        name="team_event_delete",
    ),
    path(
        "team-events/people/",
        team_event_people.TeamEventPeopleView.as_view(),
        name="team_event_people",
    ),
    path("teams/", team.TournamentTeamListView.as_view(), name="team_list_all"),
    path("fields/hours/", field_hours_views.FieldHoursView.as_view(), name="field_hours"),
    path("fields/", include(tournament_field_patterns)),
    path("referees/", include(referee_patterns)),
    path("staff/", staff.StaffRolesView.as_view(), name="staff_roles"),
    path("staff/join-settings/", staff.JoinSettingsView.as_view(), name="join_settings"),
    path(
        "volunteers/roles/",
        volunteer_peers.VolunteerPeerRolesView.as_view(),
        name="volunteer_peer_roles",
    ),
    path(
        "staff/join-warning-done/",
        staff.JoinWarningDoneView.as_view(),
        name="join_warning_done",
    ),
    path("volunteers/", include(volunteer_patterns)),
    path("my-matches/", referee.MyMatchesView.as_view(), name="my_matches"),
    path(
        "my-matches/calendar/",
        ical_views.MyMatchesCalendarView.as_view(),
        name="my_matches_calendar",
    ),
    path("activity/", activity.ActivityListView.as_view(), name="activity"),
    path("activity.csv", activity.ActivityCsvView.as_view(), name="activity_csv"),
    path(
        "mail/",
        mail_views.MailComposeView.as_view(),
        name="mail_compose",
    ),
    path(
        "mail/outgoing/",
        outgoing_mails.OutgoingMailsView.as_view(),
        name="mail_outgoing",
    ),
    path(
        "mail/outgoing/act/",
        outgoing_mails.OutgoingMailActionView.as_view(),
        name="mail_outgoing_action",
    ),
    path(
        "mail/drafts/",
        outgoing_mails.MailDraftsView.as_view(),
        name="mail_drafts",
    ),
    path(
        "mail/drafts/<int:pk>/delete/",
        outgoing_mails.MailDraftDeleteView.as_view(),
        name="mail_draft_delete",
    ),
    # The two old log pages are gone; their addresses open Outgoing mails.
    path(
        "mail/sent/",
        outgoing_mails.OutgoingRedirectView.as_view(),
        name="mail_sent_log",
    ),
    path(
        "mail/sent/<int:pk>/",
        mail_views.MailDetailView.as_view(),
        name="mail_detail",
    ),
    path(
        "notifications/settings/",
        notification_views.NotificationSettingsView.as_view(),
        name="notification_settings",
    ),
    path(
        "notifications/reminders/",
        notification_views.NotificationRemindersView.as_view(),
        name="notification_reminders",
    ),
    path(
        "notifications/",
        outgoing_mails.OutgoingRedirectView.as_view(),
        name="notification_log",
    ),
    path(
        "notifications/welcome/",
        notification_views.WelcomeEmailView.as_view(),
        name="notification_welcome",
    ),
    path(
        "notifications/lookup/",
        notification_views.NotificationLookupView.as_view(),
        name="notification_lookup",
    ),
    path(
        "notifications/me/",
        notification_views.MyNotificationsView.as_view(),
        name="my_notifications",
    ),
    path(
        "mail/templates/",
        mail_views.MailTemplateListView.as_view(),
        name="mail_template_list",
    ),
    path(
        "mail/templates/new/",
        mail_views.MailTemplateCreateView.as_view(),
        name="mail_template_create",
    ),
    path(
        "mail/recipients/",
        mail_views.MailRecipientsView.as_view(),
        name="mail_recipients",
    ),
    path(
        "mail/templates/save-text/",
        mail_views.SaveAsSavedTextView.as_view(),
        name="mail_template_save_text",
    ),
    path(
        "mail/templates/save-as/",
        mail_views.SaveAsTemplateView.as_view(),
        name="mail_template_save_as",
    ),
    path(
        "mail/templates/<int:pk>/edit/",
        mail_views.MailTemplateEditView.as_view(),
        name="mail_template_edit",
    ),
    path(
        "mail/templates/<int:pk>/delete/",
        mail_views.MailTemplateDeleteView.as_view(),
        name="mail_template_delete",
    ),
    path("volunteer/", volunteer_request.VolunteerRequestView.as_view(), name="volunteer_request"),
]
