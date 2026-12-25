"""Tournament-scoped routes under /t/<slug>/ (namespace ``tournament``)."""

from django.urls import include, path

from core.enquiries import public_views as enquiry_public_views
from core.enquiries import views as enquiry_views
from core.ical import views as ical_views
from core.mail import compose_views as mail_compose_views
from core.mail import template_views as mail_template_views
from core.notifications import views as notification_views
from core.roles import Cap
from core.standings_pdf import views as standings_pdf
from core.views import (
    accommodation,
    activity,
    application_actions,
    application_pages,
    application_retract,
    application_settings,
    applications,
    artwork_files,
    audience,
    badge_pdfs,
    badge_setup,
    calendar,
    calendar_api,
    contact_kinds,
    event_categories,
    export,
    field_types,
    join,
    league,
    locations,
    onsite,
    organizers,
    outgoing_mails,
    people,
    people_import,
    person_page,
    publish_popup,
    qualifications,
    registration,
    role_setup,
    screens,
    setup,
    setup_reminders,
    sidebar,
    staff,
    team,
    team_event,
    team_event_confirm,
    team_event_people,
    team_event_publish,
    team_import,
    todo,
    tournament,
    venue_screen,
    volunteer_accommodation,
    volunteer_checklist,
    volunteer_data,
    volunteer_form,
    volunteer_peers,
)
from core.web.routes import route
from soccer.views import (
    autoplace,
    catigoal_import,
    fixtures,
    referee,
    referee_import,
    stage,
    stage_entry,
    stage_entry_reset,
    stage_series,
    swiss,
)

app_name = "tournament"

entry_patterns = [
    route("", stage_entry.StageEntryListView, "entry_list"),
    route("new/", stage_entry.StageEntryCreateView, "entry_create"),
    route(
        "populate-from-source/",
        stage_entry_reset.StageEntryResetToSourceView,
        "entry_populate_from_source",
    ),
    route("save/", stage_entry.StageEntryBulkUpdateView, "entry_bulk_update"),
    route("<int:eid>/delete/", stage_entry.StageEntryDeleteView, "entry_delete"),
    route("<int:eid>/withdraw/", stage_entry.StageEntryWithdrawView, "entry_withdraw"),
    route("<int:eid>/activate/", stage_entry.StageEntryActivateView, "entry_activate"),
]

stage_patterns = [
    route("standings/pdf/", standings_pdf.StageStandingsPDFView, "stage_standings_pdf"),
    route("edit/", stage.StageUpdateView, "stage_edit"),
    route("delete/", stage.StageDeleteView, "stage_delete"),
    path("entries/", include(entry_patterns)),
    route("unfreeze/", stage_entry.StageUnfreezeView, "stage_unfreeze"),
    route("fixtures/checks/", stage_entry.StageContinueChecksView, "stage_continue_checks"),
    route("fixtures/new/", fixtures.StageGenerateFixturesView, "stage_generate_fixtures_confirm"),
    route("fixtures/plan/", fixtures.StagePlanFixturesView, "stage_plan_fixtures_confirm"),
    route("rounds/next/", swiss.StageNextRoundView, "stage_next_round"),
    route("rounds/next/confirm/", swiss.StageNextRoundView, "stage_next_round_confirm"),
    route("autoplace/new/", autoplace.StageAutoplaceView, "stage_autoplace_confirm"),
    route("autoplace/report/", autoplace.StageAutoplaceReportView, "stage_autoplace_report"),
]

# The old Fields pages (a league's, and the tournament's list, add and field pages) open the
# Fields & rooms page (``fields/``) on that sport or field.
field_patterns = [
    route("", locations.OldFieldsPageView, "locations_old"),
    route("new/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/edit/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/delete/", locations.OldFieldsPageView, "locations_old"),
]

tournament_field_patterns = [
    route("", locations.LocationsView, "locations"),
    route("signs/", standings_pdf.VenueSignsView, "venue_signs"),
    route("add/", locations.FieldsAddView, "locations_add"),
    route("new/", locations.OldFieldsPageView, "locations_old"),
    route("names/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/edit/", locations.OldFieldsPageView, "locations_old"),
    route("<int:pk>/delete/", locations.OldFieldsPageView, "locations_old"),
    route("locations/<int:pk>/", locations.OldFieldsPageView, "locations_old"),
]

league_patterns = [
    route("standings/pdf/", standings_pdf.StandingsPDFView, "league_standings_pdf"),
    route("overall/pdf/", standings_pdf.StandingsPDFView, "overall_standings_pdf", overall=True),
    route("", league.LeagueDetailView, "league_detail"),
    route("edit/", league.LeagueUpdateView, "league_edit"),
    route("delete/", league.LeagueDeleteView, "league_delete"),
    route("stages/reorder/", stage.StageReorderView, "stage_reorder"),
    route("stages/suggested/apply/", stage.StageApplySuggestionView, "stage_apply_suggestion"),
    path("stages/<int:pk>/", include(stage_patterns)),
    route("teams/", team.TeamListView, "team_list"),
    route("teams/<int:team_pk>/schedule/", team.TeamScheduleView, "team_schedule"),
    route("teams/<int:team_pk>/follow/", notification_views.TeamFollowView, "team_follow"),
    route("teams/new/", team.TeamCreateView, "team_create"),
    route("teams/<int:pk>/edit/", team.TeamUpdateView, "team_edit"),
    route("teams/<int:pk>/delete/", team.TeamDeleteView, "team_delete"),
    route("teams/<int:pk>/withdraw/", team.TeamWithdrawView, "team_withdraw"),
    route("teams/<int:pk>/reminders/", team.TeamRemindersView, "team_reminders"),
    route("teams/import/", team_import.TeamImportUploadView, "team_import"),
    route("teams/import/example/", team_import.TeamImportExampleView, "team_import_example"),
    route("teams/import/template.csv", team_import.TeamImportTemplateView, "team_import_template"),
    route("teams/import/confirm/", team_import.TeamImportConfirmView, "team_import_confirm"),
    path("fields/", include(field_patterns)),
]

referee_patterns = [
    route("", referee.RefereeListView, "referee_list"),
    route("planning-settings/", referee.RefereePlanSettingsView, "referee_plan_settings"),
    route("join-links/", join.JoinLinkActionView, "join_link_create"),
    route("join-links/<int:pk>/", join.JoinLinkActionView, "join_link_action"),
    route("import/", referee_import.RefereeImportUploadView, "referee_import"),
    route(
        "import/template.csv", referee_import.RefereeImportTemplateView, "referee_import_template"
    ),
    route("import/confirm/", referee_import.RefereeImportConfirmView, "referee_import_confirm"),
    route("<int:pk>/", referee.RefereeDetailView, "referee_detail"),
    route("<int:pk>/matches/", referee.RefereeMatchesView, "referee_matches"),
    route("<int:pk>/edit/", referee.RefereeEditRedirect, "referee_edit"),
    route("<int:pk>/past-events/", referee.RefereePastEventsView, "referee_past_events"),
    route(
        "<int:pk>/conflicts/<int:cid>/reason/",
        referee.RefereeConflictReasonView,
        "referee_conflict_reason",
    ),
]

# The People area: Everyone, the person forms, and the Volunteer applications tabs
# (``applications*``).
people_patterns = [
    route("", people.PeopleListView, "people"),
    route("organizers/", organizers.OrganizersView, "people_organizers"),
    route("badges.pdf", badge_pdfs.PeopleBadgesPdfView, "people_badges_pdf"),
    route("new/", people.PersonCreateView, "person_create"),
    route("accommodation/", accommodation.AccommodationView, "accommodation"),
    route("accommodation/blocks/", accommodation.AccommodationBlocksView, "accommodation_blocks"),
    route(
        "<int:pk>/accommodation/", accommodation.AccommodationConfirmView, "accommodation_confirm"
    ),
    route("<int:pk>/edit/", person_page.PersonUpdateView, "person_edit"),
    route("<int:pk>/delete/", application_retract.PersonDeleteView, "person_delete"),
    route(
        "<int:pk>/delete-application/",
        application_retract.ApplicationDeleteView,
        "application_delete",
    ),
    route("import/", people_import.PeopleImportUploadView, "people_import"),
    route("import/confirm/", people_import.PeopleImportConfirmView, "people_import_confirm"),
    route("import/template.csv", people_import.PeopleImportTemplateView, "people_import_template"),
    route("assign/inline/", people.PeopleInlineAssignView, "people_inline_assign"),
    route("peer-roles/", volunteer_peers.VolunteerPeerRolesView, "people_peer_roles"),
    route("roles/", role_setup.RolesView, "roles"),
    route("roles/permissions/", role_setup.RolePermissionsView, "role_permissions"),
    route("roles/new/", role_setup.RoleCreateView, "role_create"),
    route("roles/<int:pk>/edit/", role_setup.RoleUpdateView, "role_edit"),
    route("roles/<int:pk>/delete/", role_setup.RoleDeleteView, "role_delete"),
    route("qualifications/", qualifications.QualificationsView, "qualifications"),
    route("qualifications/new/", qualifications.QualificationEditView, "qualification_create"),
    route(
        "qualifications/<int:pk>/edit/", qualifications.QualificationEditView, "qualification_edit"
    ),
    route(
        "qualifications/<int:pk>/delete/",
        qualifications.QualificationDeleteView,
        "qualification_delete",
    ),
    route("past-tournaments/new/", role_setup.PastEventEditView, "past_event_create"),
    route("past-tournaments/<int:pk>/edit/", role_setup.PastEventEditView, "past_event_edit"),
    route("past-tournaments/<int:pk>/delete/", role_setup.PastEventDeleteView, "past_event_delete"),
    route("applications/", applications.ApplicationListView, "applications", tab="waiting"),
    route("applications/held/", applications.ApplicationListView, "applications_held", tab="held"),
    route(
        "applications/approved/",
        applications.ApplicationListView,
        "applications_approved",
        tab="approved",
    ),
    route(
        "applications/declined/",
        applications.ApplicationListView,
        "applications_declined",
        tab="declined",
    ),
    route("applications/settings/", applications.ApplicationSettingsView, "applications_settings"),
    route(
        "applications/<int:pk>/decide/",
        application_actions.ApplicationDecideView,
        "application_decide",
    ),
    route("applications/rules/", application_settings.ApplicationRulesView, "applications_rules"),
    route(
        "applications/response-times/",
        application_settings.ResponseTimesView,
        "applications_response_times",
    ),
    route(
        "applications/groups/", application_settings.ApplicationGroupsView, "applications_groups"
    ),
    route(
        "applications/notice/", application_settings.ApplicationNoticeView, "applications_notice"
    ),
    route(
        "applications/notice/mail/",
        application_settings.ApplicationNoticeMailView,
        "applications_notice_mail",
    ),
    route("applications/drafts/", application_pages.ApplicationDraftsView, "applications_drafts"),
    route(
        "applications/drafts/remind/",
        application_settings.ApplicationRemindDraftsView,
        "applications_remind_drafts",
    ),
    route("applications/mail/", application_pages.VolunteerMailLogView, "applications_mail"),
    route(
        "applications/mail/<int:pk>/",
        application_pages.VolunteerMailDetailView,
        "applications_mail_detail",
    ),
    route(
        "applications/<int:pk>/comment/",
        application_actions.ApplicationCommentView,
        "application_comment",
    ),
    route(
        "applications/<int:pk>/rejection/",
        application_actions.ApplicationRejectionView,
        "application_rejection",
    ),
    route("join-links/", staff.JoinLinksView, "join_links"),
    route("join-links/new/", staff.JoinLinkEditView, "join_link_new"),
    route("join-links/<int:pk>/edit/", staff.JoinLinkEditView, "join_link_edit"),
    route("on-site/", onsite.OnsiteDeskView, "onsite"),
    route("on-site/points/", onsite.OnsitePointsView, "onsite_points"),
    route("on-site/catering/", onsite.OnsiteCateringView, "onsite_catering"),
    route("registration/", registration.RegistrationView, "registration"),
    route("registration/export/", registration.RegistrationExportView, "registration_export"),
    route("join-links/settings/", staff.JoinSettingsView, "join_link_settings"),
    route("join-links/warning-done/", staff.JoinWarningDoneView, "join_warning_done"),
]

urlpatterns = [
    route("", tournament.TournamentDashboardView, "dashboard"),
    route("edit/", tournament.TournamentUpdateView, "edit"),
    route("schedule/edit/", tournament.ScheduleSettingsView, "schedule_settings"),
    route("setup/", setup.SetupOverviewView, "setup"),
    route("setup/move/", setup.SetupMoveView, "setup_move"),
    route("setup/modules/", setup.SetupModulesView, "setup_modules"),
    route("setup/reminders/", setup_reminders.SetupRemindersView, "setup_reminders"),
    route("setup/breaks/add/", setup.SetupBreaksAddView, "setup_breaks_add"),
    # Each opens the page that holds this setup step.
    route("setup/leagues/", setup.SetupStepRedirect, "setup_leagues", step_key="leagues"),
    route("setup/days/", setup.SetupStepRedirect, "setup_days", step_key="breaks"),
    route("setup/venue/", setup.SetupStepRedirect, "setup_venue", step_key="tables"),
    route("setup/plans/", setup.SetupStepRedirect, "setup_plans", step_key="stages"),
    route("setup/people/", setup.SetupStepRedirect, "setup_people", step_key="people"),
    route("setup/review/", setup.SetupOverviewView, "setup_review"),
    route("visibility/", tournament.TournamentVisibilityView, "visibility"),
    route("delete/", tournament.TournamentDeleteView, "delete"),
    route("export/", export.TournamentExportView, "export"),
    route("archive/", tournament.TournamentArchiveView, "archive"),
    route(
        "archive/delete-kept/", tournament.TournamentArchiveDeleteKeptView, "archive_delete_kept"
    ),
    route("refresh-catigoal/", catigoal_import.CatigoalRefreshView, "catigoal_refresh"),
    route("sidebar/pin/", sidebar.SidebarPinView, "sidebar_pin"),
    route("todo/dismiss/", todo.TodoDismissView, "todo_dismiss"),
    route("todo/restore/", todo.TodoRestoreView, "todo_restore"),
    route("leagues/", league.LeagueListRedirect, "league_list"),
    route("stage-series/", stage_series.StageSeriesView, "stage_series"),
    route("leagues/new/", league.LeagueCreateView, "league_create"),
    route("leagues/select/", league.LeagueSelectView, "league_select"),
    route("leagues/reorder/", league.LeagueReorderView, "league_reorder"),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    route("calendar/", calendar.CalendarView, "calendar"),
    route("screen/", venue_screen.VenueScreenView, "venue_screen"),
    route("screen/<slug:code>/", screens.SavedScreenView, "saved_screen"),
    route("displays/show/", screens.ShowDisplayView, "show_display"),
    route("screens/", screens.ScreensView, "screens"),
    route("screens/ready/public/", screens.ReadyDisplayPublicView, "screen_ready_public"),
    route("screens/new/", screens.ScreenEditView, "screen_create"),
    route("screens/<int:pk>/edit/", screens.ScreenEditView, "screen_edit"),
    route("screens/<int:pk>/delete/", screens.ScreenDeleteView, "screen_delete"),
    route("screens/groups/new/", screens.ScreenGroupEditView, "screen_group_create"),
    route("screens/groups/<int:pk>/edit/", screens.ScreenGroupEditView, "screen_group_edit"),
    route("screens/groups/<int:pk>/delete/", screens.ScreenGroupDeleteView, "screen_group_delete"),
    route("screens/configurations/new/", screens.ScreenConfigEditView, "screen_config_create"),
    route(
        "screens/configurations/<int:pk>/edit/", screens.ScreenConfigEditView, "screen_config_edit"
    ),
    route(
        "screens/configurations/<int:pk>/delete/",
        screens.ScreenConfigDeleteView,
        "screen_config_delete",
    ),
    route("calendar/public/", tournament.PublicCalendarDataView, "public_calendar"),
    route("calendar/paint/", calendar.CalendarPaintView, "calendar_paint"),
    route("calendar/grid-size/", calendar.CalendarGridSizeView, "calendar_grid_size"),
    route("calendar/referees/", calendar.RefereeCalendarView, "calendar_referees"),
    route("calendar/referees/paint/", calendar.RefereePaintView, "calendar_referees_paint"),
    route("calendar/data/", calendar_api.CalendarDataView, "calendar_data"),
    route("calendar/marks/", calendar_api.CalendarMarksView, "calendar_marks"),
    route("calendar/move/", calendar_api.CalendarCommandView, "calendar_move", hook="move"),
    route("calendar/swap/", calendar_api.CalendarCommandView, "calendar_swap", hook="swap"),
    # The mover checks who may move what: whoever manages the locations may empty a closed one.
    route(
        "calendar/move-column/",
        calendar_api.CalendarCommandView,
        "calendar_move_column",
        hook="move_column",
        required_caps=Cap.SCHEDULE_VIEW,
    ),
    route("calendar/shift/", calendar_api.CalendarShiftView, "calendar_shift"),
    route(
        "calendar/unplace/", calendar_api.CalendarCommandView, "calendar_unplace", hook="unplace"
    ),
    route(
        "calendar/importance/",
        calendar_api.CalendarCommandView,
        "calendar_importance",
        hook="importance",
    ),
    route(
        "calendar/schedule-automatically/",
        calendar_api.CalendarCommandView,
        "calendar_resolve",
        hook="resolve",
    ),
    route("calendar/publish/", calendar_api.CalendarPublishView, "calendar_publish"),
    route(
        "calendar/publish/preview/",
        publish_popup.CalendarPublishPreviewView,
        "calendar_publish_preview",
    ),
    route("calendar/event-move/", calendar_api.CalendarEventMoveView, "calendar_event_move"),
    route("calendar/events/plan/", calendar_api.EventPlanView, "event_plan"),
    route("calendar/events/probe/", calendar_api.EventProbeMarksView, "event_probe"),
    route("calendar/reminders/", calendar_api.CalendarRemindersView, "calendar_reminders"),
    route("audience/preview/", audience.AudiencePreviewView, "audience_preview"),
    route("calendar/links/", ical_views.ICalLinksView, "ical_links"),
    route("calendar/links/new/", ical_views.ICalLinkCreateView, "ical_link_create"),
    route("calendar/links/<int:pk>/rotate/", ical_views.ICalLinkRotateView, "ical_link_rotate"),
    route("calendar/links/<int:pk>/revoke/", ical_views.ICalLinkRevokeView, "ical_link_revoke"),
    route("field-types/", field_types.FieldTypesView, "field_types"),
    route("field-types/<int:pk>/delete/", field_types.FieldTypeDeleteView, "field_type_delete"),
    route("event-categories/", event_categories.EventCategoriesView, "event_categories"),
    route(
        "event-categories/<int:pk>/delete/",
        event_categories.EventCategoryDeleteView,
        "event_category_delete",
    ),
    route("badges/", badge_setup.BadgeSetupView, "badge_setup"),
    route("badges/sample.pdf", badge_setup.BadgeSampleView, "badge_sample"),
    route("artwork/<path:file>", artwork_files.ArtworkFileView, "artwork_file"),
    route("badges/kinds/new/", badge_setup.BadgeKindEditView, "badge_kind_create"),
    route("badges/kinds/<int:pk>/edit/", badge_setup.BadgeKindEditView, "badge_kind_edit"),
    route("badges/kinds/<int:pk>/delete/", badge_setup.BadgeKindDeleteView, "badge_kind_delete"),
    route("badges/other/new/", badge_setup.CustomBadgeEditView, "custom_badge_create"),
    route("badges/other/<int:pk>/edit/", badge_setup.CustomBadgeEditView, "custom_badge_edit"),
    route(
        "badges/other/<int:pk>/delete/", badge_setup.CustomBadgeDeleteView, "custom_badge_delete"
    ),
    route("contact-kinds/", contact_kinds.ContactKindsView, "contact_kinds"),
    route(
        "contact-kinds/<int:pk>/delete/", contact_kinds.ContactKindDeleteView, "contact_kind_delete"
    ),
    route("team-events/", team_event.TeamEventListView, "team_event_list"),
    route("team-events/new/", team_event.TeamEventCreateView, "team_event_create"),
    route("team-events/publish/", team_event_publish.TeamEventPublishView, "team_event_publish"),
    route("team-events/<int:pk>/discard/", team_event.TeamEventDiscardView, "team_event_discard"),
    route(
        "team-events/<int:pk>/take-back/",
        team_event_publish.TeamEventTakeBackView,
        "team_event_take_back",
    ),
    route("team-events/<int:pk>/edit/", team_event.TeamEventUpdateView, "team_event_edit"),
    route(
        "team-events/<int:pk>/cancel/", team_event_confirm.TeamEventCancelView, "team_event_cancel"
    ),
    route(
        "team-events/<int:pk>/reinstate/",
        team_event_confirm.TeamEventReinstateView,
        "team_event_reinstate",
    ),
    route(
        "team-events/<int:pk>/delete/", team_event_confirm.TeamEventDeleteView, "team_event_delete"
    ),
    route("team-events/people/", team_event_people.TeamEventPeopleView, "team_event_people"),
    route("teams/", team.TournamentTeamListView, "team_list_all"),
    route("teams/badges.pdf", badge_pdfs.TeamBadgesPdfView, "team_badges_pdf"),
    path("fields/", include(tournament_field_patterns)),
    path("referees/", include(referee_patterns)),
    path("people/", include(people_patterns)),
    route("my-schedule/", referee.MyMatchesView, "my_matches"),
    route("my-schedule/calendar/", ical_views.MyMatchesCalendarView, "my_matches_calendar"),
    # An earlier address; links and bookmarks to it keep working.
    route("my-matches/", referee.MyMatchesOldRedirect, "my_matches_old"),
    route("activity/", activity.ActivityListView, "activity"),
    route("activity.csv", activity.ActivityCsvView, "activity_csv"),
    route("mail/", mail_compose_views.MailComposeView, "mail_compose"),
    route("mail/outgoing/", outgoing_mails.OutgoingMailsView, "mail_outgoing"),
    route("mail/outgoing/act/", outgoing_mails.OutgoingMailActionView, "mail_outgoing_action"),
    route("mail/drafts/", outgoing_mails.MailDraftsView, "mail_drafts"),
    route("mail/drafts/<int:pk>/delete/", outgoing_mails.MailDraftDeleteView, "mail_draft_delete"),
    # Opens Outgoing mails, as ``notifications/`` does.
    route("mail/sent/", outgoing_mails.OutgoingRedirectView, "mail_sent_log"),
    route("mail/sent/<int:pk>/", mail_compose_views.MailDetailView, "mail_detail"),
    route(
        "notifications/settings/",
        notification_views.NotificationSettingsView,
        "notification_settings",
    ),
    route(
        "notifications/reminders/",
        notification_views.NotificationRemindersView,
        "notification_reminders",
    ),
    route("notifications/", outgoing_mails.OutgoingRedirectView, "notification_log"),
    route("notifications/welcome/", notification_views.WelcomeEmailView, "notification_welcome"),
    route(
        "notifications/lookup/", notification_views.NotificationLookupView, "notification_lookup"
    ),
    route("notifications/me/", notification_views.MyNotificationsView, "my_notifications"),
    route("mail/templates/", mail_template_views.MailTemplateListView, "mail_template_list"),
    route(
        "mail/templates/new/", mail_template_views.MailTemplateCreateView, "mail_template_create"
    ),
    route("mail/recipients/", mail_compose_views.MailRecipientsView, "mail_recipients"),
    route(
        "mail/templates/save-text/",
        mail_template_views.SaveAsSavedTextView,
        "mail_template_save_text",
    ),
    route(
        "mail/templates/save-as/", mail_template_views.SaveAsTemplateView, "mail_template_save_as"
    ),
    route(
        "mail/templates/<int:pk>/edit/",
        mail_template_views.MailTemplateEditView,
        "mail_template_edit",
    ),
    route(
        "mail/templates/<int:pk>/delete/",
        mail_template_views.MailTemplateDeleteView,
        "mail_template_delete",
    ),
    route("volunteer/", volunteer_form.VolunteerFormView, "volunteer_form"),
    route("volunteer/retract/", application_retract.VolunteerRetractView, "volunteer_retract"),
    route(
        "volunteer/checklist/", volunteer_checklist.VolunteerChecklistView, "volunteer_checklist"
    ),
    route(
        "volunteer/accommodation/",
        volunteer_accommodation.VolunteerAccommodationView,
        "volunteer_accommodation",
    ),
    route(
        "volunteer/accommodation/files/<int:file_pk>/",
        volunteer_accommodation.AccommodationFileView,
        "accommodation_file",
    ),
    route("volunteer/data/", volunteer_data.VolunteerDataView, "volunteer_data"),
    route("volunteer/ask/", enquiry_public_views.VolunteerAskView, "volunteer_ask"),
    route("contact/", enquiry_public_views.ContactView, "contact"),
    route("mail/enquiries/", enquiry_views.EnquiryListView, "mail_enquiries"),
    route("mail/enquiries/mailbox/", enquiry_views.EnquiryMailboxView, "mail_enquiry_mailbox"),
    route("mail/enquiries/<int:pk>/", enquiry_views.EnquiryDetailView, "mail_enquiry_detail"),
]
