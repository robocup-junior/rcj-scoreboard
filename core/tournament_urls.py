"""Tournament-scoped routes under /t/<slug>/ (namespace ``tournament``)."""

from django.urls import include, path

from core.enquiries import public_views as enquiry_public_views
from core.enquiries import views as enquiry_views
from core.ical import views as ical_views
from core.mail import compose_views as mail_compose_views
from core.mail import template_views as mail_template_views
from core.notifications import views as notification_views
from core.standings_pdf import views as standings_pdf
from core.views import (
    accommodation,
    activity,
    application_decide,
    application_form,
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
    catigoal_import,
    contact_kinds,
    event_categories,
    export,
    field_types,
    join,
    league,
    locations,
    onsite,
    outgoing_mails,
    people,
    people_import,
    person_page,
    publish_popup,
    qualifications,
    referee,
    referee_calendar,
    referee_import,
    registration,
    role_setup,
    screens,
    setup_modules,
    setup_wizard,
    sidebar,
    staff,
    stage,
    stage_entry,
    stage_series,
    team,
    team_event,
    team_event_confirm,
    team_event_people,
    team_event_publish,
    team_import,
    todo,
    tournament,
    venue_screen,
    visa_letters,
    volunteer_accommodation,
    volunteer_data,
    volunteer_form,
    volunteer_groups,
    volunteer_message,
    volunteer_sections,
    volunteer_steps,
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
    path(
        "standings/pdf/", standings_pdf.StageStandingsPDFView.as_view(), name="stage_standings_pdf"
    ),
    path("edit/", stage.StageUpdateView.as_view(), name="stage_edit"),
    path("delete/", stage.StageDeleteView.as_view(), name="stage_delete"),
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

# The old Fields pages (a league's, and the tournament's list, add and field pages) open the
# Fields & rooms page (``fields/``) on that sport or field.
_old_fields = locations.OldFieldsPageView.as_view()
field_patterns = [
    path("", _old_fields, name="locations_old"),
    path("new/", _old_fields, name="locations_old"),
    path("<int:pk>/", _old_fields, name="locations_old"),
    path("<int:pk>/edit/", _old_fields, name="locations_old"),
    path("<int:pk>/delete/", _old_fields, name="locations_old"),
]

tournament_field_patterns = [
    path("", locations.LocationsView.as_view(), name="locations"),
    path("signs/", standings_pdf.VenueSignsView.as_view(), name="venue_signs"),
    path("add/", locations.FieldsAddView.as_view(), name="locations_add"),
    path("new/", _old_fields, name="locations_old"),
    path("names/", _old_fields, name="locations_old"),
    path("<int:pk>/", _old_fields, name="locations_old"),
    path("<int:pk>/edit/", _old_fields, name="locations_old"),
    path("<int:pk>/delete/", _old_fields, name="locations_old"),
    path("locations/<int:pk>/", _old_fields, name="locations_old"),
]

league_patterns = [
    path("standings/pdf/", standings_pdf.StandingsPDFView.as_view(), name="league_standings_pdf"),
    path(
        "overall/pdf/",
        standings_pdf.StandingsPDFView.as_view(overall=True),
        name="overall_standings_pdf",
    ),
    path("", league.LeagueDetailView.as_view(), name="league_detail"),
    path("edit/", league.LeagueUpdateView.as_view(), name="league_edit"),
    path("delete/", league.LeagueDeleteView.as_view(), name="league_delete"),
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
    path("teams/<int:pk>/withdraw/", team.TeamWithdrawView.as_view(), name="team_withdraw"),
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
    path(
        "planning-settings/",
        referee.RefereePlanSettingsView.as_view(),
        name="referee_plan_settings",
    ),
    path("join-links/", join.JoinLinkActionView.as_view(), name="join_link_create"),
    path("join-links/<int:pk>/", join.JoinLinkActionView.as_view(), name="join_link_action"),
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
    path("<int:pk>/edit/", referee.RefereeEditRedirect.as_view(), name="referee_edit"),
    path(
        "<int:pk>/past-events/",
        referee.RefereePastEventsView.as_view(),
        name="referee_past_events",
    ),
    path(
        "<int:pk>/conflicts/<int:cid>/reason/",
        referee.RefereeConflictReasonView.as_view(),
        name="referee_conflict_reason",
    ),
]

# The People area: Everyone, the person forms, and the Volunteer applications tabs
# (``applications*``).
people_patterns = [
    path("", people.PeopleListView.as_view(), name="people"),
    path("badges.pdf", badge_pdfs.PeopleBadgesPdfView.as_view(), name="people_badges_pdf"),
    path("new/", people.PersonCreateView.as_view(), name="person_create"),
    path("accommodation/", accommodation.AccommodationView.as_view(), name="accommodation"),
    path(
        "accommodation/blocks/",
        accommodation.AccommodationBlocksView.as_view(),
        name="accommodation_blocks",
    ),
    path(
        "<int:pk>/accommodation/",
        accommodation.AccommodationConfirmView.as_view(),
        name="accommodation_confirm",
    ),
    path(
        "<int:pk>/accommodation/no-bed/",
        accommodation.AccommodationNoBedView.as_view(),
        name="accommodation_no_bed",
    ),
    path("<int:pk>/edit/", person_page.PersonUpdateView.as_view(), name="person_edit"),
    path(
        "<int:pk>/delete/",
        application_retract.PersonOrApplicationDeleteView.as_view(),
        name="person_delete",
    ),
    path(
        "<int:pk>/delete-application/",
        application_retract.ApplicationDeleteView.as_view(),
        name="application_delete",
    ),
    path("import/", people_import.PeopleImportUploadView.as_view(), name="people_import"),
    path(
        "import/confirm/",
        people_import.PeopleImportConfirmView.as_view(),
        name="people_import_confirm",
    ),
    path(
        "import/template.csv",
        people_import.PeopleImportTemplateView.as_view(),
        name="people_import_template",
    ),
    path(
        "assign/inline/",
        people.PeopleInlineAssignView.as_view(),
        name="people_inline_assign",
    ),
    path("groups/", volunteer_groups.VolunteerGroupsView.as_view(), name="volunteer_groups"),
    path("roles/", role_setup.RolesView.as_view(), name="roles"),
    path("roles/permissions/", role_setup.RolePermissionsView.as_view(), name="role_permissions"),
    path("roles/new/", role_setup.RoleCreateView.as_view(), name="role_create"),
    path("roles/<int:pk>/edit/", role_setup.RoleUpdateView.as_view(), name="role_edit"),
    path("roles/<int:pk>/delete/", role_setup.RoleDeleteView.as_view(), name="role_delete"),
    path("qualifications/", qualifications.QualificationsView.as_view(), name="qualifications"),
    path(
        "qualifications/new/",
        qualifications.QualificationCreateView.as_view(),
        name="qualification_create",
    ),
    path(
        "qualifications/<int:pk>/edit/",
        qualifications.QualificationUpdateView.as_view(),
        name="qualification_edit",
    ),
    path(
        "qualifications/<int:pk>/delete/",
        qualifications.QualificationDeleteView.as_view(),
        name="qualification_delete",
    ),
    path(
        "applications/",
        applications.ApplicationListView.as_view(tab="waiting"),
        name="applications",
    ),
    path(
        "applications/with-committees/",
        applications.ApplicationListView.as_view(tab="committee"),
        name="applications_committee",
    ),
    path(
        "applications/acceptance-emails/",
        applications.ApplicationListView.as_view(tab="emails"),
        name="applications_emails",
    ),
    path(
        "applications/decide/",
        application_decide.ApplicationsDecideView.as_view(),
        name="applications_decide",
    ),
    path(
        "applications/waiting-list/",
        applications.ApplicationListView.as_view(tab="waitlist"),
        name="applications_waitlist",
    ),
    path(
        "applications/approved/",
        applications.ApplicationListView.as_view(tab="approved"),
        name="applications_approved",
    ),
    path(
        "applications/declined/",
        applications.ApplicationListView.as_view(tab="declined"),
        name="applications_declined",
    ),
    path(
        "applications/withdrawn/",
        applications.ApplicationListView.as_view(tab="withdrawn"),
        name="applications_withdrawn",
    ),
    path(
        "applications/form/",
        application_form.ApplicationFormView.as_view(),
        name="applications_form",
    ),
    path(
        "applications/form/preview/",
        application_form.ApplicationFormPreviewView.as_view(),
        name="applications_form_preview",
    ),
    path(
        "applications/form/settings/",
        application_form.ApplicationFormSettingsView.as_view(),
        name="applications_form_settings",
    ),
    path(
        "applications/form/texts/<str:key>/",
        application_form.FormTextView.as_view(),
        name="applications_form_text",
    ),
    path(
        "applications/settings/",
        application_settings.ApplicationSettingsView.as_view(),
        name="applications_settings",
    ),
    path(
        "applications/<int:pk>/decide/",
        application_decide.ApplicationDecideView.as_view(),
        name="application_decide",
    ),
    path(
        "applications/rules/",
        application_settings.ApplicationRulesView.as_view(),
        name="applications_rules",
    ),
    path(
        "applications/response-times/",
        application_settings.ResponseTimesView.as_view(),
        name="applications_response_times",
    ),
    path(
        "applications/groups/",
        application_settings.ApplicationGroupsView.as_view(),
        name="applications_groups",
    ),
    path(
        "applications/notice/",
        application_settings.ApplicationNoticeView.as_view(),
        name="applications_notice",
    ),
    path(
        "applications/notice/mail/",
        application_settings.ApplicationNoticeMailView.as_view(),
        name="applications_notice_mail",
    ),
    path(
        "applications/drafts/",
        application_pages.ApplicationDraftsView.as_view(),
        name="applications_drafts",
    ),
    path(
        "applications/drafts/remind/",
        application_settings.ApplicationRemindDraftsView.as_view(),
        name="applications_remind_drafts",
    ),
    path(
        "applications/mail/",
        application_pages.VolunteerMailLogView.as_view(),
        name="applications_mail",
    ),
    path(
        "applications/mail/<int:pk>/",
        application_pages.VolunteerMailDetailView.as_view(),
        name="applications_mail_detail",
    ),
    path(
        "applications/<int:pk>/comment/",
        applications.ApplicationCommentView.as_view(),
        name="application_comment",
    ),
    path(
        "applications/<int:pk>/rejection/",
        applications.ApplicationRejectionView.as_view(),
        name="application_rejection",
    ),
    path("join-links/", staff.JoinLinksView.as_view(), name="join_links"),
    path("join-links/new/", staff.JoinLinkEditView.as_view(), name="join_link_new"),
    path("join-links/<int:pk>/edit/", staff.JoinLinkEditView.as_view(), name="join_link_edit"),
    path("on-site/", onsite.OnsiteDeskView.as_view(), name="onsite"),
    path("on-site/points/", onsite.OnsitePointsView.as_view(), name="onsite_points"),
    path("on-site/no-shows/", onsite.NoShowsView.as_view(), name="onsite_no_shows"),
    path("on-site/no-shows/<int:pk>/", onsite.NoShowMarkView.as_view(), name="onsite_no_show"),
    path("on-site/catering/", onsite.OnsiteCateringView.as_view(), name="onsite_catering"),
    path("registration/", registration.RegistrationView.as_view(), name="registration"),
    path(
        "registration/export/",
        registration.RegistrationExportView.as_view(),
        name="registration_export",
    ),
    path("visa-letters/", visa_letters.VisaLettersView.as_view(), name="visa_letters"),
    path("join-links/settings/", staff.JoinSettingsView.as_view(), name="join_link_settings"),
]

urlpatterns = [
    path("", tournament.TournamentDashboardView.as_view(), name="dashboard"),
    path("edit/", tournament.TournamentUpdateView.as_view(), name="edit"),
    path("schedule/edit/", tournament.ScheduleSettingsView.as_view(), name="schedule_settings"),
    path("setup/", setup_wizard.SetupOverviewView.as_view(), name="setup"),
    path("setup/move/", setup_wizard.SetupMoveView.as_view(), name="setup_move"),
    path("setup/modules/", setup_modules.SetupModulesView.as_view(), name="setup_modules"),
    path("setup/reminders/", setup_wizard.SetupRemindersView.as_view(), name="setup_reminders"),
    path("setup/breaks/add/", setup_wizard.SetupBreaksAddView.as_view(), name="setup_breaks_add"),
    # The addresses of the old wizard's pages, now steps inside the normal pages.
    path(
        "setup/leagues/",
        setup_wizard.StepRedirect.as_view(step_key="leagues"),
        name="setup_leagues",
    ),
    path("setup/days/", setup_wizard.StepRedirect.as_view(step_key="breaks"), name="setup_days"),
    path("setup/venue/", setup_wizard.StepRedirect.as_view(step_key="tables"), name="setup_venue"),
    path("setup/plans/", setup_wizard.StepRedirect.as_view(step_key="stages"), name="setup_plans"),
    path(
        "setup/people/", setup_wizard.StepRedirect.as_view(step_key="people"), name="setup_people"
    ),
    path("setup/review/", setup_wizard.SetupOverviewView.as_view(), name="setup_review"),
    path("visibility/", tournament.TournamentVisibilityView.as_view(), name="visibility"),
    path("delete/", tournament.TournamentDeleteView.as_view(), name="delete"),
    path("export/", export.TournamentExportView.as_view(), name="export"),
    path("archive/", tournament.TournamentArchiveView.as_view(), name="archive"),
    path(
        "archive/delete-kept/",
        tournament.TournamentArchiveDeleteKeptView.as_view(),
        name="archive_delete_kept",
    ),
    path(
        "refresh-catigoal/",
        catigoal_import.CatigoalRefreshView.as_view(),
        name="catigoal_refresh",
    ),
    path("sidebar/pin/", sidebar.SidebarPinView.as_view(), name="sidebar_pin"),
    path("todo/dismiss/", todo.TodoDismissView.as_view(), name="todo_dismiss"),
    path("todo/restore/", todo.TodoRestoreView.as_view(), name="todo_restore"),
    path("leagues/", league.LeagueListRedirect.as_view(), name="league_list"),
    path("stage-series/", stage_series.StageSeriesView.as_view(), name="stage_series"),
    path("leagues/new/", league.LeagueCreateView.as_view(), name="league_create"),
    path("leagues/select/", league.LeagueSelectView.as_view(), name="league_select"),
    path("leagues/reorder/", league.LeagueReorderView.as_view(), name="league_reorder"),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    path("calendar/", calendar.CalendarView.as_view(), name="calendar"),
    path("screen/", venue_screen.VenueScreenView.as_view(), name="venue_screen"),
    path("screen/<slug:code>/", screens.SavedScreenView.as_view(), name="saved_screen"),
    path("displays/show/", screens.ShowDisplayView.as_view(), name="show_display"),
    path("screens/", screens.ScreensView.as_view(), name="screens"),
    path(
        "screens/ready/public/",
        screens.ReadyDisplayPublicView.as_view(),
        name="screen_ready_public",
    ),
    path("screens/new/", screens.ScreenCreateView.as_view(), name="screen_create"),
    path("screens/<int:pk>/edit/", screens.ScreenUpdateView.as_view(), name="screen_edit"),
    path("screens/<int:pk>/delete/", screens.ScreenDeleteView.as_view(), name="screen_delete"),
    path(
        "screens/groups/new/", screens.ScreenGroupCreateView.as_view(), name="screen_group_create"
    ),
    path(
        "screens/groups/<int:pk>/edit/",
        screens.ScreenGroupUpdateView.as_view(),
        name="screen_group_edit",
    ),
    path(
        "screens/groups/<int:pk>/delete/",
        screens.ScreenGroupDeleteView.as_view(),
        name="screen_group_delete",
    ),
    path(
        "screens/configurations/new/",
        screens.ScreenConfigCreateView.as_view(),
        name="screen_config_create",
    ),
    path(
        "screens/configurations/<int:pk>/edit/",
        screens.ScreenConfigUpdateView.as_view(),
        name="screen_config_edit",
    ),
    path(
        "screens/configurations/<int:pk>/delete/",
        screens.ScreenConfigDeleteView.as_view(),
        name="screen_config_delete",
    ),
    path("calendar/public/", tournament.PublicCalendarDataView.as_view(), name="public_calendar"),
    path("calendar/paint/", calendar.CalendarPaintView.as_view(), name="calendar_paint"),
    path("calendar/grid-size/", calendar.CalendarGridSizeView.as_view(), name="calendar_grid_size"),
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
    path(
        "calendar/unplace/",
        calendar_api.CalendarUnplaceView.as_view(),
        name="calendar_unplace",
    ),
    path(
        "calendar/importance/",
        calendar_api.CalendarImportanceView.as_view(),
        name="calendar_importance",
    ),
    path(
        "calendar/schedule-automatically/",
        calendar_api.CalendarResolveView.as_view(),
        name="calendar_resolve",
    ),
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
    path("field-types/", field_types.FieldTypesView.as_view(), name="field_types"),
    path(
        "field-types/<int:pk>/delete/",
        field_types.FieldTypeDeleteView.as_view(),
        name="field_type_delete",
    ),
    path(
        "event-categories/",
        event_categories.EventCategoriesView.as_view(),
        name="event_categories",
    ),
    path(
        "event-categories/<int:pk>/delete/",
        event_categories.EventCategoryDeleteView.as_view(),
        name="event_category_delete",
    ),
    path("badges/", badge_setup.BadgeSetupView.as_view(), name="badge_setup"),
    path("badges/sample.pdf", badge_setup.BadgeSampleView.as_view(), name="badge_sample"),
    path("artwork/<path:file>", artwork_files.ArtworkFileView.as_view(), name="artwork_file"),
    path("badges/kinds/new/", badge_setup.BadgeKindCreateView.as_view(), name="badge_kind_create"),
    path(
        "badges/kinds/<int:pk>/edit/",
        badge_setup.BadgeKindUpdateView.as_view(),
        name="badge_kind_edit",
    ),
    path(
        "badges/kinds/<int:pk>/delete/",
        badge_setup.BadgeKindDeleteView.as_view(),
        name="badge_kind_delete",
    ),
    path(
        "badges/other/new/", badge_setup.CustomBadgeCreateView.as_view(), name="custom_badge_create"
    ),
    path(
        "badges/other/<int:pk>/edit/",
        badge_setup.CustomBadgeUpdateView.as_view(),
        name="custom_badge_edit",
    ),
    path(
        "badges/other/<int:pk>/delete/",
        badge_setup.CustomBadgeDeleteView.as_view(),
        name="custom_badge_delete",
    ),
    path(
        "contact-kinds/",
        contact_kinds.ContactKindsView.as_view(),
        name="contact_kinds",
    ),
    path(
        "contact-kinds/<int:pk>/delete/",
        contact_kinds.ContactKindDeleteView.as_view(),
        name="contact_kind_delete",
    ),
    path("team-events/", team_event.TeamEventListView.as_view(), name="team_event_list"),
    path("team-events/new/", team_event.TeamEventCreateView.as_view(), name="team_event_create"),
    path(
        "team-events/publish/",
        team_event_publish.TeamEventPublishView.as_view(),
        name="team_event_publish",
    ),
    path(
        "team-events/<int:pk>/discard/",
        team_event.TeamEventDiscardView.as_view(),
        name="team_event_discard",
    ),
    path(
        "team-events/<int:pk>/take-back/",
        team_event_publish.TeamEventTakeBackView.as_view(),
        name="team_event_take_back",
    ),
    path(
        "team-events/<int:pk>/edit/",
        team_event.TeamEventUpdateView.as_view(),
        name="team_event_edit",
    ),
    path(
        "team-events/<int:pk>/cancel/",
        team_event_confirm.TeamEventCancelView.as_view(),
        name="team_event_cancel",
    ),
    path(
        "team-events/<int:pk>/reinstate/",
        team_event_confirm.TeamEventReinstateView.as_view(),
        name="team_event_reinstate",
    ),
    path(
        "team-events/<int:pk>/delete/",
        team_event_confirm.TeamEventDeleteView.as_view(),
        name="team_event_delete",
    ),
    path(
        "team-events/people/",
        team_event_people.TeamEventPeopleView.as_view(),
        name="team_event_people",
    ),
    path("teams/", team.TournamentTeamListView.as_view(), name="team_list_all"),
    path("teams/badges.pdf", badge_pdfs.TeamBadgesPdfView.as_view(), name="team_badges_pdf"),
    path("fields/", include(tournament_field_patterns)),
    path("referees/", include(referee_patterns)),
    path("people/", include(people_patterns)),
    path("my-schedule/", referee.MyMatchesView.as_view(), name="my_matches"),
    path(
        "my-schedule/calendar/",
        ical_views.MyMatchesCalendarView.as_view(),
        name="my_matches_calendar",
    ),
    # The page used to be called "My matches"; old links and bookmarks keep working.
    path(
        "my-matches/",
        referee.MyMatchesOldRedirect.as_view(),
        name="my_matches_old",
    ),
    path("activity/", activity.ActivityListView.as_view(), name="activity"),
    path("activity.csv", activity.ActivityCsvView.as_view(), name="activity_csv"),
    path(
        "mail/",
        mail_compose_views.MailComposeView.as_view(),
        name="mail_compose",
    ),
    path(
        "mail/volunteers/",
        volunteer_message.VolunteerMessageView.as_view(),
        name="mail_volunteers",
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
        mail_compose_views.MailDetailView.as_view(),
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
        mail_template_views.MailTemplateListView.as_view(),
        name="mail_template_list",
    ),
    path(
        "mail/templates/new/",
        mail_template_views.MailTemplateCreateView.as_view(),
        name="mail_template_create",
    ),
    path(
        "mail/recipients/",
        mail_compose_views.MailRecipientsView.as_view(),
        name="mail_recipients",
    ),
    path(
        "mail/templates/save-text/",
        mail_template_views.SaveAsSavedTextView.as_view(),
        name="mail_template_save_text",
    ),
    path(
        "mail/templates/save-as/",
        mail_template_views.SaveAsTemplateView.as_view(),
        name="mail_template_save_as",
    ),
    path(
        "mail/templates/<int:pk>/edit/",
        mail_template_views.MailTemplateEditView.as_view(),
        name="mail_template_edit",
    ),
    path(
        "mail/templates/<int:pk>/delete/",
        mail_template_views.MailTemplateDeleteView.as_view(),
        name="mail_template_delete",
    ),
    path("volunteer/", volunteer_form.VolunteerFormView.as_view(), name="volunteer_form"),
    path(
        "volunteer/retract/",
        application_retract.VolunteerRetractView.as_view(),
        name="volunteer_retract",
    ),
    path(
        "volunteer/answer/", volunteer_steps.VolunteerAnswerView.as_view(), name="volunteer_answer"
    ),
    path(
        "volunteer/withdraw/",
        volunteer_steps.VolunteerWithdrawView.as_view(),
        name="volunteer_withdraw",
    ),
    path(
        "volunteer/checklist/",
        volunteer_sections.VolunteerChecklistView.as_view(),
        name="volunteer_checklist",
    ),
    path(
        "volunteer/accommodation/",
        volunteer_accommodation.VolunteerAccommodationView.as_view(),
        name="volunteer_accommodation",
    ),
    path(
        "volunteer/accommodation/files/<int:file_pk>/",
        accommodation.AccommodationFileView.as_view(),
        name="accommodation_file",
    ),
    path(
        "volunteer/visa-letter/<int:file_pk>/",
        visa_letters.VisaLetterFileView.as_view(),
        name="visa_letter_file",
    ),
    path("volunteer/data/", volunteer_data.VolunteerDataView.as_view(), name="volunteer_data"),
    path(
        "volunteer/ask/",
        enquiry_public_views.VolunteerAskRedirectView.as_view(),
        name="volunteer_ask",
    ),
    path("contact/", enquiry_public_views.ContactRedirectView.as_view(), name="contact"),
    path("mail/enquiries/", enquiry_views.EnquiryListView.as_view(), name="mail_enquiries"),
    path(
        "mail/enquiries/mailbox/",
        enquiry_views.EnquiryMailboxView.as_view(),
        name="mail_enquiry_mailbox",
    ),
    path(
        "mail/enquiries/<int:pk>/",
        enquiry_views.EnquiryDetailView.as_view(),
        name="mail_enquiry_detail",
    ),
]
