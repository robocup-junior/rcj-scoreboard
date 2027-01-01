from django.contrib.auth.mixins import LoginRequiredMixin
from django.templatetags.static import static as static_url
from django.urls import URLResolver, get_resolver

from core import mixins
from core.mixins import SiteAdminRequiredMixin
from core.views.accommodation import BedConfirmersGate
from core.views.applications import _ApplicationDeciderMixin
from core.views.registration import CventCasesGate
from core.views.role_setup import RolesPageGate
from core.views.volunteer_peers import _PeerRolesGate
from documents.portal import TeamPortalMixin
from documents.review import _ReviewerOrHostRequiredMixin, _ReviewerRequiredMixin
from interviews.score_views import _ScoreMixin
from regional.views.base import OpenRegionMixin, RegionMixin
from regional.views.elections import ElectionPageMixin
from soccer.views.match_edit import MatchEditAccessMixin


def test_root_favicon_redirects_to_the_static_icon(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 302
    assert response.url == static_url("favicon.ico")


def test_root_mounts_and_namespaces_registered():
    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    assert {"admin/", "api/v1/soccer/", "accounts/", "t/<slug:slug>/", ""} <= prefixes
    assert {"soccer_api", "accounts", "core", "tournament", "rescue"} <= set(
        resolver.namespace_dict
    )


# Most specific first: the first gate found in a view's MRO names its access rule.
GATES = (
    MatchEditAccessMixin,
    TeamPortalMixin,
    _ReviewerOrHostRequiredMixin,
    _ReviewerRequiredMixin,
    _ScoreMixin,
    _ApplicationDeciderMixin,
    _PeerRolesGate,
    RolesPageGate,
    CventCasesGate,
    BedConfirmersGate,
    ElectionPageMixin,
    RegionMixin,
    OpenRegionMixin,
    mixins.CapabilityRequiredMixin,
    mixins.LoginRequiredVisibleMixin,
    mixins.PublicOrMemberMixin,
    mixins.RegionAdminRequiredMixin,
    SiteAdminRequiredMixin,
    LoginRequiredMixin,
    mixins.RoleRequiredMixin,
)

EXPECTED_GATES = {
    "RoleRequiredMixin(has_required_role=MatchRefereeAppOpenView)": {
        "soccer:match_referee_app_open",
    },
    "RoleRequiredMixin(has_required_role=JumpView)": {"soccer:dashboard_jump_to_match"},
    "CapabilityRequiredMixin(GET=SCHEDULE_VIEW, POST=TOURNAMENT_SETTINGS)": {
        "tournament:event_categories",
    },
    "CapabilityRequiredMixin(GET=TOURNAMENT_SETTINGS, POST=TOURNAMENT_SETTINGS)": {
        "tournament:event_category_delete",
    },
    "CapabilityRequiredMixin(GET=SCHEDULE_VIEW, POST=SCHEDULE_EDIT)": {
        "rescue:stage_run",
        "rescue:stage_runs",
        "tournament:team_event_list",
        "tournament:calendar_reminders",
    },
    "CapabilityRequiredMixin(SCHEDULE_EDIT; has_required_role=_EventObjectMixin)": {
        "tournament:team_event_cancel",
        "tournament:team_event_discard",
        "tournament:team_event_take_back",
        "tournament:team_event_delete",
        "tournament:team_event_edit",
        "tournament:team_event_reinstate",
    },
    "CapabilityRequiredMixin(SCHEDULE_EDIT; has_required_role=_BlockObjectMixin; capability_league=_BlockObjectMixin)": {},
    "CapabilityRequiredMixin(LEAGUE_CONFIGURE; has_required_role=InspectionScopeMixin)": {
        "inspection:setup",
        "inspection:hub",
        "inspection:checklists",
        "inspection:checklist_edit",
    },
    "CapabilityRequiredMixin(INTERVIEWS_CONFIGURE; has_required_role=InterviewsScopeMixin)": {
        "interviews:hub",
        "interviews:assignments",
        "interviews:status",
        "interviews:schedule",
        "interviews:templates",
        "interviews:template_new",
        "interviews:template_edit",
        "interviews:template_delete",
        "interviews:interview_add",
        "interviews:interview_edit",
        "interviews:interview_delete",
        "interviews:team",
        "interviews:score_reopen",
        "interviews:conflict_clear",
    },
    "CapabilityRequiredMixin(LEAGUE_CONFIGURE)": {
        "tournament:todo_dismiss",
        "tournament:todo_restore",
        "rescue:stage_create",
        "rescue:stage_status",
        "rescue:stage_map_delete",
        "rescue:stage_map_editor",
        "rescue:stage_map_check",
        "rescue:stage_map_check_tick",
        "rescue:stage_map_ready",
        "rescue:stage_map_export",
        "rescue:stage_map_png",
        "rescue:stage_map_targets_pdf",
        "rescue:stage_map_import",
        "rescue:stage_maps",
        "rescue:stage_maps_pdf",
        "rescue:rule_set_edit",
        "rescue:stage_rules",
        "rescue:stage_rescore",
        "rescue:stage_map_element_types",
        "rescue:stage_map_element_type_new",
        "rescue:stage_map_element_type_edit",
        "rescue:map_tiles",
        "rescue:map_tiles_pdf",
        "rescue:map_tile_new",
        "rescue:map_tile_edit",
        "rescue:map_tile_preview",
        "soccer:inspection_surplus_robots",
        "tournament:entry_activate",
        "tournament:entry_create",
        "tournament:entry_delete",
        "tournament:entry_populate_from_source",
        "tournament:entry_bulk_update",
        "tournament:entry_withdraw",
        "tournament:league_edit",
        "tournament:stage_apply_suggestion",
        "tournament:stage_delete",
        "tournament:stage_edit",
        "tournament:stage_reorder",
        "tournament:stage_unfreeze",
        "tournament:team_create",
        "tournament:team_delete",
        "tournament:team_edit",
        "tournament:team_reminders",
        "tournament:team_withdraw",
        "tournament:team_import",
        "tournament:team_import_confirm",
        "tournament:team_import_template",
        "tournament:team_import_example",
    },
    "CapabilityRequiredMixin(LEAGUE_CONFIGURE; sport=rescue)": {
        "rescue:ranking_overall",
        "rescue:ranking_runs",
        "rescue:ranking_documents",
        "rescue:ranking_interviews",
        "rescue:ranking_graph",
        "rescue:ranking_graph_edit",
    },
    "CapabilityRequiredMixin(LEAGUE_CONFIGURE; sport=soccer)": {
        "soccer:ranking_overall",
        "soccer:ranking_matches",
        "soccer:ranking_documents",
        "soccer:ranking_interviews",
        "soccer:ranking_graph",
        "soccer:ranking_graph_edit",
        "tournament:stage_series",
    },
    "CapabilityRequiredMixin(REFEREES_MANAGE; sport=soccer)": {
        "tournament:calendar_referees_paint",
        "tournament:referee_edit",
        "tournament:referee_past_events",
        "tournament:referee_import",
        "tournament:referee_import_confirm",
        "tournament:referee_import_template",
        "soccer:referee_plan",
        "soccer:referee_plan_preview",
        "soccer:referee_plan_apply",
        "tournament:referee_plan_settings",
    },
    "CapabilityRequiredMixin(DOCS_CONFIGURE; sport=soccer)": {},
    "CapabilityRequiredMixin(DOCS_CONFIGURE)": {
        "soccer:award_ranking_override",
        "soccer:award_ranking_gameplay_override",
        "documents:hub",
        "documents:submissions",
        "documents:reviewers",
        "documents:answers",
        "documents:import_teams",
        "documents:tournament_types",
        "documents:tournament_type_edit",
        "documents:tournament_type_update",
        "documents:add",
        "documents:add_files",
        "documents:settings",
        "documents:files",
        "documents:delete",
        "documents:reset",
        "documents:teams",
        "documents:review_reopen",
        "documents:review_overview",
        "documents:review_clear_conflict",
    },
    "CapabilityRequiredMixin(DOCS_CONFIGURE; sport=rescue)": {},
    "CapabilityRequiredMixin(TEAM_RESOURCES)": {
        "cabinet:browse",
        "cabinet:everyone",
        "cabinet:file",
        "cabinet:league",
        "cabinet:sport",
        "cabinet:team",
    },
    "CapabilityRequiredMixin(RESULTS_CORRECT; capability_league=MatchNoteReviewView)": {
        "soccer:match_note_review",
    },
    "CapabilityRequiredMixin(RESULTS_CORRECT; capability_league=MatchReopenView)": {
        "soccer:match_reopen",
        "soccer:match_reopen_confirm",
    },
    "CapabilityRequiredMixin(RESULTS_CORRECT)": {
        "rescue:stage_run_note_review",
    },
    "CapabilityRequiredMixin(RESULTS_ENTER)": {
        "rescue:stage_run_edit",
        "rescue:stage_run_inspection_confirm",
        "rescue:stage_technical_challenge",
    },
    # Result staff or the judge seated on the run.
    "CapabilityRequiredMixin(RESULTS_ENTER; has_required_role=JudgeRunViewBase)": {
        "rescue:stage_run_judge_line",
        "rescue:stage_run_judge_maze",
        "rescue:stage_run_judge_simulation",
    },
    "CapabilityRequiredMixin(RESULTS_ENTER; sport=soccer)": {
        "soccer:results_entry",
    },
    "CapabilityRequiredMixin(RESULTS_ENTER; sport=soccer; capability_league=MatchResultJSONView)": {
        "soccer:match_result_json",
    },
    "CapabilityRequiredMixin(RESULTS_ENTER; sport=soccer; capability_league=MatchEntryRowView)": {
        "soccer:match_entry_row",
    },
    "CapabilityRequiredMixin(SCHEDULE_EDIT; capability_league=MatchScheduleView)": {
        "soccer:match_schedule",
    },
    "CapabilityRequiredMixin(SCHEDULE_EDIT; capability_league=MatchTeamsView)": {
        "soccer:match_teams",
    },
    "CapabilityRequiredMixin(SCHEDULE_EDIT)": {
        "tournament:calendar_marks",
        "tournament:calendar_publish_preview",
        "tournament:calendar_move",
        "tournament:calendar_swap",
        "tournament:calendar_shift",
        "tournament:calendar_unplace",
        "tournament:calendar_importance",
        "tournament:calendar_resolve",
        "tournament:calendar_publish",
        "tournament:calendar_event_move",
        "tournament:team_event_create",
        "tournament:team_event_publish",
        "tournament:event_plan",
        "tournament:event_probe",
        "soccer:advance_confirm",
        "soccer:advance_preview",
        "soccer:advance_report",
        "soccer:advance_teams",
        "soccer:advance_seeding",
        "soccer:advance_pairings",
        "soccer:advance_generate",
        "soccer:advance_placement",
        "soccer:stage_schedule",
        "soccer:stage_rest_clashes",
        "soccer:stage_ripple",
        "soccer:stage_publish",
        "soccer:final_ranking_publish",
        "soccer:place_override",
        "soccer:qualify_override",
        "tournament:stage_autoplace_confirm",
        "tournament:stage_autoplace_report",
        "tournament:stage_generate_fixtures_confirm",
        "tournament:stage_plan_fixtures_confirm",
        "tournament:stage_next_round",
        "tournament:stage_next_round_confirm",
    },
    "CapabilityRequiredMixin(SCHEDULE_VIEW)": {
        "tournament:locations",
        "tournament:locations_add",
        "tournament:locations_old",
        "rescue:fields_old",
        "tournament:audience_preview",
        "tournament:calendar_referees",
        "tournament:calendar_move_column",
        "tournament:calendar",
        "tournament:calendar_data",
        "tournament:calendar_grid_size",
        "tournament:ical_link_create",
        "tournament:ical_links",
        "soccer:stage_progress",
        "tournament:stage_continue_checks",
    },
    "CapabilityRequiredMixin(RANKING_VIEW)": {
        "rescue:stage_ranking",
        "rescue:stage_ranking_print",
    },
    "CapabilityRequiredMixin(INSPECTION_RECORD; capability_league=TeamInspectionMixin)": {
        "inspection:photo_delete",
        "inspection:photo_image",
        "inspection:photo_upload",
        "inspection:robot_rename",
        "inspection:team",
    },
    "CapabilityRequiredMixin(INSPECTION_RECORD)": {
        "soccer:robot_module_attach",
        "soccer:robot_module_detach",
    },
    "CapabilityRequiredMixin(SOCCER_MODULES_MANAGE)": {
        "soccer:robot_module_register",
    },
    "CapabilityRequiredMixin(INSPECTION_OVERRIDE; capability_league=TeamInspectionMixin)": {
        "inspection:robot_clear",
    },
    "CapabilityRequiredMixin(SOCCER_MODULES_MANAGE; sport=soccer)": {
        "soccer:module_delete",
        "soccer:module_edit",
    },
    "CapabilityRequiredMixin(GET=INSPECTION_RECORD, POST=SOCCER_MODULES_MANAGE; sport=soccer)": {
        "soccer:modules",
        "tournament:setup_modules",
    },
    "CapabilityRequiredMixin(VOLUNTEERS_MANAGE; sport=rescue)": {
        "rescue:people",
    },
    "CapabilityRequiredMixin(VOLUNTEERS_MANAGE; sport=onstage)": {
        "onstage:people",
    },
    "CapabilityRequiredMixin(VOLUNTEERS_MANAGE; sport=soccer)": {
        "soccer:people",
    },
    # Everyone: a sport's committee sees its own sport (core.views.people._PeopleAccessMixin);
    # its POST adds and removes organizers.
    "CapabilityRequiredMixin(GET=VOLUNTEERS_MANAGE, POST=TOURNAMENT_HOSTS_MANAGE)": {
        "tournament:people",
    },
    "CapabilityRequiredMixin(VOLUNTEERS_MANAGE)": {
        "tournament:mail_enquiries",
        "tournament:mail_enquiry_detail",
        "tournament:applications_remind_drafts",
        "tournament:applications_drafts",
        "tournament:applications_mail",
        "tournament:applications_mail_detail",
        "tournament:person_create",
        "tournament:people_inline_assign",
        "tournament:people_badges_pdf",
    },
    "CapabilityRequiredMixin(STAFF_GRANT)": {
        "tournament:applications",
        "tournament:applications_approved",
        "tournament:applications_declined",
        "tournament:applications_held",
        "tournament:applications_waitlist",
    },
    "CapabilityRequiredMixin(MAIL_SEND)": {
        "tournament:notification_log",
        "tournament:notification_lookup",
        "tournament:mail_detail",
        "tournament:mail_sent_log",
        "tournament:mail_outgoing",
        "tournament:mail_drafts",
        "tournament:mail_draft_delete",
        "tournament:mail_outgoing_action",
    },
    "CapabilityRequiredMixin(MAIL_SEND; has_required_role=_LocMailMixin)": {
        "tournament:mail_compose",
        "tournament:mail_recipients",
    },
    "CapabilityRequiredMixin(MAIL_TEMPLATES_MANAGE)": {
        "tournament:mail_template_create",
        "tournament:mail_template_save_as",
        "tournament:mail_template_save_text",
        "tournament:mail_template_delete",
        "tournament:mail_template_edit",
        "tournament:mail_template_list",
    },
    "CapabilityRequiredMixin(TOURNAMENT_VOLUNTEERS_MANAGE)": {
        "tournament:applications_settings",
        "tournament:person_delete",
        "tournament:application_delete",
        "tournament:onsite",
        "tournament:onsite_catering",
        "tournament:onsite_points",
        "tournament:accommodation_blocks",
        "tournament:person_edit",
        "tournament:people_import",
        "tournament:people_import_confirm",
        "tournament:people_import_template",
    },
    "RolesPageGate": {
        "tournament:roles",
        "tournament:role_permissions",
    },
    "RoleRequiredMixin(has_required_role=VisaLettersView)": {"tournament:visa_letters"},
    "CventCasesGate": {
        "tournament:registration",
        "tournament:registration_export",
    },
    "BedConfirmersGate": {
        "tournament:accommodation",
        "tournament:accommodation_confirm",
        "tournament:accommodation_decline",
    },
    "CapabilityRequiredMixin(TOURNAMENT_VOLUNTEERS_MANAGE; has_required_role=RoleEditGate)": {
        "tournament:qualification_create",
        "tournament:qualification_delete",
        "tournament:qualification_edit",
        "tournament:qualifications",
        "tournament:role_create",
        "tournament:role_delete",
    },
    "CapabilityRequiredMixin(TOURNAMENT_VOLUNTEERS_MANAGE; has_required_role=RoleRulesGate)": {
        "tournament:role_edit",
    },
    "CapabilityRequiredMixin(TOURNAMENT_CATIGOAL_REFRESH)": {
        "tournament:catigoal_refresh",
    },
    "CapabilityRequiredMixin(TOURNAMENT_FIELDS_MANAGE)": {
        "tournament:calendar_paint",
        "tournament:field_types",
        "tournament:field_type_delete",
    },
    "CapabilityRequiredMixin(TOURNAMENT_REFEREE_CONFLICT_REASONS; sport=soccer)": {
        "tournament:referee_conflict_reason",
    },
    "CapabilityRequiredMixin(TOURNAMENT_ACTIVITY_VIEW)": {
        "tournament:activity",
        "tournament:activity_csv",
    },
    "CapabilityRequiredMixin(TOURNAMENT_LEAGUES_MANAGE)": {
        "tournament:league_create",
        "tournament:league_delete",
        "tournament:league_reorder",
        "tournament:league_select",
    },
    "CapabilityRequiredMixin(TOURNAMENT_MAPS_COPY)": {
        "rescue:stage_map_save_as",
    },
    "CapabilityRequiredMixin(SCREENS_MANAGE)": {
        "tournament:screens",
        "tournament:screen_ready_public",
        "tournament:screen_create",
        "tournament:screen_edit",
        "tournament:screen_delete",
        "tournament:screen_group_create",
        "tournament:screen_group_edit",
        "tournament:screen_group_delete",
        "tournament:screen_config_create",
        "tournament:screen_config_edit",
        "tournament:screen_config_delete",
    },
    "CapabilityRequiredMixin(TOURNAMENT_SETTINGS)": {
        "tournament:live_feed",
        "tournament:mail_enquiry_mailbox",
        "tournament:applications_rules",
        "tournament:applications_form",
        "tournament:applications_form_preview",
        "tournament:applications_form_settings",
        "tournament:applications_form_text",
        "tournament:applications_response_times",
        "tournament:applications_groups",
        "tournament:applications_notice",
        "tournament:applications_notice_mail",
        "tournament:join_links",
        "tournament:join_link_new",
        "tournament:join_link_edit",
        "tournament:contact_kinds",
        "tournament:badge_setup",
        "tournament:badge_sample",
        "tournament:artwork_file",
        "tournament:badge_kind_create",
        "tournament:badge_kind_edit",
        "tournament:badge_kind_delete",
        "tournament:custom_badge_create",
        "tournament:custom_badge_edit",
        "tournament:custom_badge_delete",
        "tournament:contact_kind_delete",
        "tournament:archive",
        "tournament:archive_delete_kept",
        "tournament:export",
        "tournament:delete",
        "tournament:edit",
        "tournament:ical_link_revoke",
        "tournament:ical_link_rotate",
        "tournament:schedule_settings",
        "tournament:join_link_action",
        "tournament:join_link_create",
        "tournament:setup",
        "tournament:visibility",
        "tournament:setup_days",
        "tournament:setup_leagues",
        "tournament:setup_people",
        "tournament:setup_plans",
        "tournament:setup_review",
        "tournament:setup_venue",
        "tournament:notification_settings",
        "tournament:notification_welcome",
        "tournament:team_event_people",
        "tournament:setup_move",
        "tournament:venue_signs",
        "tournament:league_standings_pdf",
        "tournament:overall_standings_pdf",
        "tournament:stage_standings_pdf",
        "tournament:join_link_settings",
        "tournament:join_warning_done",
        "tournament:setup_breaks_add",
        "tournament:notification_reminders",
        "tournament:setup_reminders",
    },
    "_ReviewerOrHostRequiredMixin": {
        "documents:review_file",
    },
    "_ReviewerRequiredMixin": {
        "documents:review_team",
        "documents:review_save",
        "documents:review_submit",
        "documents:review_ask_reopen",
        "documents:review_conflict",
    },
    "_ScoreMixin": {
        "interviews:score",
        "interviews:score_save",
        "interviews:score_submit",
        "interviews:score_conflict",
        "interviews:score_ask_reopen",
    },
    "_ApplicationDeciderMixin": {
        "tournament:application_decide",
    },
    "_ApplicationDeciderMixin(has_required_role=_ApplicationApproverMixin)": {
        "tournament:application_comment",
        "tournament:application_rejection",
    },
    "_PeerRolesGate": {
        "tournament:people_peer_roles",
    },
    "LoginRequiredMixin": {
        "core:app_start",
        "core:profile",
        "core:organizer_request_create",
        "core:organizer_request_list",
        "core:organizer_request_review",
        "core:sport_order",
        "core:whats_new",
        "regional:start",
        "regional:profile",
        "regional:profile_picture",
        "regional:add",  # the view then answers 403 to anybody but a site admin
    },
    # A region's pages by the circle they ask for (regional/access.py). "public" opens to
    # everybody from the day the region is started; a declined region has no public page.
    "RegionMixin(public)": {
        "regional:region",
        "regional:committee",
        "regional:bylaws",
        "regional:rules",
        "regional:rule_graph",
        "regional:member_picture",
    },
    # A vote's own page: the public rule signed out; signed in, every region not declined,
    # because anybody with an account may endorse a candidate. The view then shows people
    # outside the region closed votes and elections of people only.
    "ElectionPageMixin": {"regional:election"},
    "RegionMixin(participant)": {
        "regional:contact_public",
        "regional:institution_scan",
        "regional:election_stand",
        "regional:election_vote",
        "regional:election_key",
        "regional:election_key_register",
        "regional:election_key_copy",
    },
    "RegionMixin(insider)": {
        "regional:application",
        "regional:bylaws_propose",
        "regional:bylaws_draft_sent",
        "regional:bylaws_draft_call",
        "regional:bylaws_draft_discard",
        "regional:rule_edit",
        "regional:log",
    },
    "RegionMixin(manager)": {
        "regional:edit",
        "regional:founder_accept",
        "regional:institution_scan_upload",
        "regional:seat_add",
        "regional:seat_end",
        "regional:election_new",
        "regional:election_open",
        "regional:election_close",
    },
    "RegionMixin(admin)": {"regional:review", "regional:institution_confirm"},
    # Any signed-in account may ask to join a region or register an institution or a team.
    "OpenRegionMixin": {
        "regional:join",
        "regional:institution_add",
        "regional:team_add",
        "regional:election_endorse",
        # An institution's page: the view shows each person the parts that concern them, and
        # anybody signed in may ask to act for the institution.
        "regional:institution",
        "regional:institution_ask",
        # Each checks in the view who may: an admin of the institution (a site admin while it
        # has none, or to remove one), the sender of an invitation or a manager of the region.
        "regional:institution_request",
        "regional:institution_admin_remove",
        "regional:institution_invite",
        "regional:invitation_take_back",
        # The view asks regional.log who may read it: the institution's admins and the
        # region's insiders.
        "regional:institution_log",
    },
    "LoginRequiredVisibleMixin": {
        "tournament:sidebar_pin",
        "tournament:my_matches",
        "tournament:my_matches_old",
        "tournament:volunteer_form",
        "tournament:volunteer_retract",
        "tournament:volunteer_checklist",
        "tournament:volunteer_data",
        "tournament:volunteer_ask",
        "tournament:volunteer_accommodation",
        "tournament:accommodation_file",
        "tournament:visa_letter_file",
    },
    "CapabilityRequiredMixin(VOLUNTEERS_MANAGE; has_required_role=_PersonPageMixin)": {
        "tournament:person_edit",
    },
    "LoginRequiredVisibleMixin(has_required_role=MyNotificationsView)": {
        "tournament:my_notifications",
    },
    "LoginRequiredVisibleMixin(has_required_role=MyMatchesCalendarView)": {
        "tournament:my_matches_calendar",
    },
    "MatchEditAccessMixin": {
        "soccer:match_edit",
        "soccer:match_referee_app",
        "soccer:match_referee_app_revoke",
        "soccer:match_code_redirect",
        "soccer:match_code_redirect_path",
        "soccer:match_inspection_confirm",
    },
    "MatchEditAccessMixin(has_required_role=_RefereeAssignmentView)": {
        "soccer:match_referee_assign",
        "soccer:match_referee_remove",
        "soccer:match_referee_pin",
    },
    "PublicOrMemberMixin": {
        "tournament:contact",
        "tournament:team_schedule",
        "tournament:team_follow",
        "rescue:landing",
        "onstage:landing",
        "soccer:landing",
        "rescue:stage",
        "soccer:league_next_matches",
        "soccer:league_standings",
        "soccer:live_scores",
        "soccer:field_overlay",
        "soccer:next_matches",
        "soccer:schedule",
        "soccer:stage_standings",
        "tournament:dashboard",
        "tournament:entry_list",
        "tournament:league_detail",
        "tournament:venue_screen",
        "tournament:saved_screen",
        "tournament:show_display",
        "tournament:public_calendar",
        "tournament:league_list",
        "tournament:referee_detail",
        "tournament:referee_list",
        "tournament:referee_matches",
        "tournament:team_list",
        "tournament:team_list_all",
        "tournament:team_badges_pdf",
    },
    "RegionAdminRequiredMixin": {
        "core:catigoal_import",
        "core:catigoal_import_confirm",
        "core:tournament_create",
    },
    # A team's own pages: a signed-in contact of the team, or staff who may view as team.
    "TeamPortalMixin": {
        "portal:documents",
        "portal:files",
        "portal:calendar_data",
        "portal:cabinet_file",
        "portal:calendar",
        "portal:document",
        "portal:document_upload_image",
        "portal:answer",
        "portal:answer_file",
        "portal:answer_file_remove",
        "portal:submit",
        "portal:share",
        "portal:autosave_setting",
        "portal:home",
    },
    "SiteAdminRequiredMixin": {
        "core:checkin_points",
        "core:backup_start",
        "core:backup_status",
        "core:mail_sending",
        "core:question_list",
        "core:question_detail",
        "inspection:library",
        "inspection:library_edit",
        "rescue_rules:library",
        "rescue_rules:library_edit",
        "inspection:library_copy",
        "inspection:library_delete",
        "rescue_rules:library_copy",
        "rescue_tiles:library",
        "rescue_tiles:library_edit",
        "rescue_tiles:library_copy",
        "rescue_tiles:library_new",
        "rescue_tiles:library_preview",
        "rescue_tiles:library_pdf",
        "rescue_elements:library",
        "rescue_elements:library_new",
        "rescue_elements:library_edit",
        "rescue_elements:library_copy",
        "documents:scoring_library",
        "documents:scoring_library_edit",
        "documents:scoring_library_copy",
        "interviews:library",
        "interviews:library_new",
        "interviews:library_edit",
        "interviews:library_delete",
        "interviews:library_copy",
        "documents:type_edit",
        "documents:type_copy",
        "documents:types",
        "documents:types_export",
        "core:shortlink_create",
        "core:shortlink_delete",
        "core:shortlink_edit",
        "core:shortlink_list",
        "core:shortlink_qr",
        "core:past_tournament_create",
        "core:past_tournament_delete",
        "core:past_tournament_edit",
        "core:past_tournament_list",
    },
    # Public pages, the login flow, and views that check access themselves (API tokens,
    # signed mail links).
    "ungated": {
        "accounts:login",
        "accounts:login_sent",
        "accounts:logout",
        "accounts:verify",
        "android_assetlinks",
        "apple_app_site_association",
        "core:ical_feed",  # the export token in the URL is the whole credential
        "live_api:events",  # a controller's bearer token is checked in the view
        "live_api:matches",
        "live_api:team",
        "core:home",
        "core:apply_confirm",  # the token in the mailed link is the credential
        "core:apply_sent",
        "core:contact",
        "core:volunteer_list",
        "core:join",
        "core:join_code",
        "core:mail_click",
        "core:mail_open",
        "core:script_catalog",
        "core:set_language",
        "core:notify_manage",
        "core:notify_confirm",
        "core:notify_follow",
        "core:shortlink_redirect",
        "documents:answer_image",  # the image key in the URL is the credential
        "documents:my_reviews",  # signed in with a reviewer row (404 for anyone else)
        "interviews:my_interviews",  # signed in holding interviews.score (404 for anyone else)
        "favicon",
        "healthz",
        "metrics",  # active Django staff or a dedicated Prometheus token
        "referee_app_link",
        "regional:index",  # lists accredited regions; those being founded only when signed in
        # Addressed by the election's public id and answered without looking at who asks: a
        # ballot is admitted by its signature.
        "regional:ballot_roll",
        "regional:ballot_cast",
        "regional:ballot_list",
        "regional:institution_letter",  # an admin of the institution, checked in the view
        "regional:team_confirm",  # an admin of the team's institution or a site admin, in the view
        # The token in the mailed link is the credential; only the account of the invited
        # address accepts, by a POST.
        "regional:invitation",
        # The public map builders: no sign-in, nothing stored (the POSTs answer for the map they are given).
        "rescue_public:home",
        "rescue_public:line",
        "rescue_public:maze",
        "rescue_public:cards",
        "rescue_public:check",
        "rescue_public:png",
        "rescue_public:targets_pdf",
        "soccer_api:match_detail",
        "soccer_api:match_result",
        "soccer_api:match_conditions",
        "soccer_api:match_events",
    },
}


def _named_routes(patterns, namespace=""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            if pattern.namespace == "admin":
                continue
            prefix = f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
            yield from _named_routes(pattern.url_patterns, prefix)
        elif pattern.name:
            yield namespace + pattern.name, pattern.callback


def _cap_name(cap):
    return getattr(cap, "name", str(cap))


def _overrides(view):
    """View-specific access hooks, so deleting one changes the label."""
    out = []
    for hook in ("has_required_role", "capability_league"):
        owner = next((k for k in view.__mro__ if hook in vars(k)), None)
        if owner is not None and owner not in GATES and owner.__module__ != mixins.__name__:
            out.append(f"{hook}={owner.__name__}")
    return out


def _gate(callback):
    view = getattr(callback, "view_class", None)
    gate = next((g for g in GATES if g in getattr(view, "__mro__", ())), None)
    if gate is None:
        return "ungated"
    parts = []
    if gate is mixins.CapabilityRequiredMixin:
        caps = view.required_caps
        if isinstance(caps, dict):
            caps = ", ".join(f"{method}={_cap_name(cap)}" for method, cap in sorted(caps.items()))
        else:
            caps = _cap_name(caps)
        parts.append(caps)
        if sport := getattr(view, "capability_sport", None):
            parts.append(f"sport={sport}")
    if gate is RegionMixin:
        parts.append(view.need)
    parts += _overrides(view)
    return f"{gate.__name__}({'; '.join(parts)})" if parts else gate.__name__


def test_every_route_has_the_expected_access_gate():
    """Pins who may open each page, so dropping or weakening a gate fails here.

    The mixins themselves are tested in core/tests/test_mixins.py. A new route, or a
    deliberate change of gate or capability, needs a matching edit to EXPECTED_GATES.
    """
    expected = {name: gate for gate, names in EXPECTED_GATES.items() for name in names}
    actual = {
        name: _gate(callback) for name, callback in _named_routes(get_resolver().url_patterns)
    }
    mismatches = {
        name: (expected.get(name, "missing"), actual.get(name, "missing"))
        for name in expected.keys() | actual.keys()
        if expected.get(name) != actual.get(name)
    }
    assert mismatches == {}, "route: (expected gate, actual gate)"
