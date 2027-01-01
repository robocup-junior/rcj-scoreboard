"""The archive lock over every route the resolver knows (#45, #213).

The routes, the world they point at and the callers are the access matrix's
(``core/tests/access_matrix_helpers.py``), so both suites walk the same list. This module
adds what archiving does to each route, and ``test_every_route_has_an_archive_rule``
fails, naming the route, until a new one is listed here:

* ``READ_ONLY``: tournament pages with no unsafe handler; archiving changes nothing;
* ``LOCKED``: every unsafe method the view handles answers 423 when archived;
* ``ALLOWED``: views that set ``allow_when_archived``, with the reason;
* ``ROOT``: root-mounted routes, each with what it does to an archived tournament;
  the Django admin (``admin/``) and DEBUG media (``^media/``) by prefix.

For each route x league x handled method, ``test_route_on_an_archived_tournament`` asks
every caller, on a private and on a public tournament: a write answers 423 exactly where
the live tournament would have let the caller in (outsiders keep their 404 / 403 / login
page), reads keep their live answer, and nothing in the database, MEDIA_ROOT or the mail
outbox changes. Then the same write on the unarchived tournament is not locked.
"""

from __future__ import annotations

import pytest
from django.test import Client

from core.mixins import PublicOrMemberMixin, RoleRequiredMixin
from core.models import Tournament
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.models import Person
from core.tests.access_matrix_declarations import Outcome
from core.tests.access_matrix_helpers import (
    CALLERS,
    GLOBAL_ROUTES,
    TOURNAMENT_ROUTES,
    _gate_outcome,
    build_world,
    crash_note,
    expected_outcome,
    new_client,
    observed_outcome,
    route_kwargs,
    send,
    url_for,
)
from core.tests.archive_lock_helpers import (  # noqa: F401  (_fresh_rate_limits: autouse fixture)
    Snapshot,
    _fresh_rate_limits,
    request,
    set_archived,
    unsafe_methods,
)
from core.tests.factories import PersonFactory, TeamFactory, UserFactory
from documents.portal import TeamPortalMixin
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# The inventory
# ---------------------------------------------------------------------------

READ_ONLY = frozenset(
    {
        # Makes no token on an archived tournament (test_referee_app_mint).
        "soccer:match_referee_app_open",
        "tournament:contact",  # redirects to the contact page
        "tournament:volunteer_ask",
        "tournament:registration_export",
        "tournament:qualifications",
        "tournament:onsite_catering",  # the caterer's counts
        "tournament:badge_sample",
        "tournament:artwork_file",
        "tournament:show_display",
        "soccer:match_entry_row",
        "soccer:referee_plan_preview",
        "tournament:referee_detail",  # forwards to the person's page, or the read-only page
        "tournament:referee_edit",  # the retired edit URL: forwards to the person's page
        "tournament:dashboard",
        "tournament:calendar",
        "tournament:setup",
        "tournament:setup_people",
        "tournament:setup_review",
        "tournament:setup_days",
        "tournament:setup_leagues",
        "tournament:setup_plans",
        "tournament:setup_venue",
        "tournament:calendar_data",
        "tournament:audience_preview",
        "tournament:calendar_referees",
        "tournament:calendar_marks",
        "tournament:calendar_publish_preview",
        "tournament:league_list",
        "tournament:league_detail",
        "tournament:venue_screen",
        "tournament:saved_screen",
        "tournament:screens",
        "tournament:public_calendar",
        "tournament:entry_list",
        "tournament:stage_autoplace_report",
        "tournament:team_list",
        "tournament:team_list_all",
        "tournament:referee_list",
        "tournament:referee_matches",
        "tournament:locations_old",
        "rescue:fields_old",
        "tournament:my_matches",
        "tournament:my_matches_old",
        "tournament:mail_sent_log",
        "tournament:mail_outgoing",
        "tournament:mail_drafts",
        "tournament:mail_enquiries",
        "tournament:volunteer_checklist",
        "tournament:accommodation_file",
        "tournament:visa_letter_file",
        "tournament:mail_detail",
        "tournament:notification_log",
        "tournament:notification_lookup",
        "tournament:mail_template_list",
        "soccer:schedule",
        "soccer:live_scores",
        "soccer:field_overlay",
        "soccer:next_matches",
        "soccer:league_next_matches",
        "soccer:league_standings",
        "soccer:stage_standings",
        "soccer:results_entry",
        "soccer:stage_progress",
        "tournament:stage_continue_checks",
        "soccer:advance_preview",
        "soccer:advance_report",
        "soccer:advance_pairings",
        "soccer:advance_placement",
        "inspection:hub",
        "inspection:photo_image",
        "rescue:landing",
        "onstage:landing",
        "rescue:stage",
        "rescue:stage_ranking",
        "rescue:stage_ranking_print",
        "rescue:stage_map_check",
        "rescue:stage_map_export",
        "rescue:stage_map_png",
        "rescue:stage_map_targets_pdf",
        "rescue:stage_maps_pdf",
        "rescue:stage_run_judge",
        "rescue:stage_run_judge_maze",
        "rescue:stage_run_judge_start",
        "rescue:stage_run_judge_scoring",
        "rescue:stage_run_judge_review",
        "rescue:stage_run_judge_team_photo",
        "rescue:stage_run_judge_robot_photo",
        "rescue:map_tiles_pdf",
        "tournament:team_schedule",
        "tournament:team_import_template",
        "tournament:team_import_example",
        "tournament:referee_import_template",
        "tournament:roles",
        "tournament:role_permissions",
        "tournament:applications",
        "tournament:applications_approved",
        "tournament:applications_declined",
        "tournament:applications_held",
        "tournament:applications_waitlist",
        "tournament:applications_drafts",
        "tournament:applications_mail",
        "tournament:applications_mail_detail",
        "tournament:applications_settings",
        "tournament:applications_form",
        "tournament:applications_form_preview",
        "tournament:join_links",
        "tournament:join_link_new",
        "tournament:join_link_edit",
        "tournament:people_import_template",
        "tournament:activity",
        "tournament:activity_csv",
        "tournament:export",
        "tournament:ical_links",
        "tournament:team_event_list",
        "soccer:landing",
        "soccer:ranking_graph",
        "rescue:ranking_graph",
        "soccer:people",
        "rescue:people",
        "onstage:people",
        "documents:submissions",
        "documents:answers",
        "documents:my_reviews",
        "documents:review_team",
        "documents:review_overview",
        "documents:review_file",
        "documents:import_teams",
        "documents:answer_image",
        "cabinet:browse",  # a listing
        "cabinet:file",  # a download
        "portal:home",
        "portal:documents",
        "portal:files",
        "portal:calendar_data",
        "portal:cabinet_file",
        "portal:document",
        "interviews:hub",
        "interviews:status",
        "interviews:team",
        "interviews:my_interviews",
        "interviews:score",
    }
)

LOCKED = frozenset(
    {
        "tournament:live_feed",
        "tournament:registration",
        "tournament:visa_letters",
        "tournament:accommodation",
        "tournament:accommodation_blocks",
        "tournament:accommodation_confirm",
        "tournament:accommodation_decline",
        "tournament:volunteer_accommodation",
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
        "tournament:volunteer_retract",
        "tournament:onsite",  # check-ins and vouchers on the desk
        "tournament:onsite_points",
        "tournament:applications_notice",
        "tournament:applications_notice_mail",
        "tournament:mail_enquiry_detail",
        "tournament:mail_enquiry_mailbox",
        "portal:calendar",
        "portal:document_upload_image",
        "portal:answer",
        "portal:answer_file",
        "portal:answer_file_remove",
        "portal:submit",
        "portal:share",
        "portal:autosave_setting",
        "cabinet:everyone",
        "cabinet:sport",
        "cabinet:league",
        "cabinet:team",
        "documents:hub",
        "documents:reviewers",
        "documents:review_save",
        "documents:review_submit",
        "documents:review_reopen",
        "documents:review_ask_reopen",
        "documents:review_conflict",
        "documents:review_clear_conflict",
        "documents:settings",
        "documents:files",
        "documents:add",
        "documents:add_files",
        "documents:delete",
        "documents:reset",
        "documents:teams",
        "documents:tournament_types",
        "documents:tournament_type_edit",
        "documents:tournament_type_update",
        "inspection:checklists",
        "inspection:checklist_edit",
        "tournament:locations",
        "tournament:locations_add",
        "tournament:sidebar_pin",
        "tournament:calendar_grid_size",
        "tournament:edit",
        "tournament:schedule_settings",
        "tournament:referee_plan_settings",
        "tournament:notification_settings",
        "tournament:notification_welcome",
        "tournament:mail_outgoing_action",
        "tournament:mail_draft_delete",
        "tournament:my_notifications",
        "tournament:team_follow",
        "tournament:delete",
        "tournament:catigoal_refresh",
        "tournament:visibility",
        "tournament:setup_move",
        "tournament:league_standings_pdf",
        "tournament:overall_standings_pdf",
        "tournament:stage_standings_pdf",
        "tournament:stage_series",
        "tournament:join_link_settings",
        "tournament:join_warning_done",
        "tournament:people_peer_roles",
        "tournament:setup_breaks_add",
        "inspection:setup",
        "tournament:notification_reminders",
        "tournament:join_link_action",
        "tournament:join_link_create",
        "tournament:setup_reminders",
        "tournament:application_decide",
        "tournament:application_comment",
        "tournament:application_rejection",
        "tournament:applications_rules",
        "tournament:applications_form_settings",
        "tournament:applications_form_text",
        "tournament:applications_response_times",
        "tournament:applications_groups",
        "tournament:applications_remind_drafts",
        "tournament:league_create",
        "tournament:league_select",
        "tournament:league_reorder",
        "tournament:todo_dismiss",
        "tournament:todo_restore",
        "tournament:league_edit",
        "tournament:league_delete",
        "tournament:stage_apply_suggestion",
        "tournament:stage_reorder",
        "tournament:stage_edit",
        "tournament:stage_delete",
        "tournament:entry_create",
        "tournament:entry_populate_from_source",
        "tournament:entry_bulk_update",
        "tournament:entry_delete",
        "tournament:entry_withdraw",
        "tournament:entry_activate",
        "tournament:stage_unfreeze",
        "tournament:stage_generate_fixtures_confirm",
        "tournament:stage_plan_fixtures_confirm",
        "tournament:stage_next_round",
        "tournament:stage_next_round_confirm",
        "tournament:stage_autoplace_confirm",
        "tournament:team_create",
        "tournament:team_edit",
        "tournament:team_reminders",
        "tournament:team_delete",
        "tournament:team_withdraw",
        "tournament:team_import",
        "tournament:team_import_confirm",
        "tournament:field_types",
        "tournament:field_type_delete",
        "tournament:referee_past_events",
        "tournament:calendar_referees_paint",
        "tournament:referee_conflict_reason",
        "tournament:people",
        "tournament:mail_compose",
        "tournament:mail_template_create",
        "tournament:mail_template_save_as",
        "tournament:mail_template_save_text",
        "tournament:mail_recipients",
        "tournament:mail_template_edit",
        "tournament:mail_template_delete",
        "soccer:match_edit",
        "soccer:match_teams",
        "soccer:match_referee_app",
        "soccer:match_referee_app_revoke",
        "soccer:match_inspection_confirm",
        "soccer:match_referee_assign",
        "soccer:match_referee_remove",
        "soccer:match_referee_pin",
        "soccer:referee_plan",
        "soccer:referee_plan_apply",
        "soccer:match_result_json",
        "soccer:match_note_review",
        "soccer:match_reopen",
        "soccer:match_reopen_confirm",
        "soccer:advance_confirm",
        "soccer:advance_teams",
        "soccer:advance_seeding",
        "soccer:advance_generate",
        "inspection:team",
        "inspection:robot_clear",
        "inspection:robot_rename",
        "soccer:inspection_surplus_robots",
        "soccer:robot_module_register",
        "soccer:robot_module_attach",
        "soccer:robot_module_detach",
        "inspection:photo_upload",
        "inspection:photo_delete",
        "soccer:modules",
        "tournament:setup_modules",
        "soccer:module_edit",
        "soccer:module_delete",
        "rescue:rule_set_edit",
        "rescue:stage_rules",
        "rescue:stage_rescore",
        "rescue:stage_judge_screen",
        "rescue:stage_judge_screen_data",
        "rescue:stage_map_element_types",
        "rescue:stage_map_element_type_new",
        "rescue:stage_map_element_type_edit",
        "rescue:map_tiles",
        "rescue:map_tile_new",
        "rescue:map_tile_edit",
        "rescue:map_tile_preview",
        "rescue:stage_create",
        "rescue:stage_status",
        "rescue:stage_maps",
        "rescue:stage_map_editor",
        "rescue:stage_map_delete",
        "rescue:stage_map_import",
        "rescue:stage_map_check_tick",
        "rescue:stage_map_ready",
        "rescue:stage_map_save_as",
        "rescue:stage_runs",
        "rescue:stage_run",
        "rescue:stage_run_edit",
        "rescue:stage_run_judge_draft",
        "rescue:stage_run_judge_preview",
        "rescue:stage_run_judge_advance",
        "rescue:stage_run_judge_no_show",
        "rescue:stage_run_judge_sign",
        "rescue:stage_run_judge_unsign_captain",
        "rescue:stage_run_judge_submit",
        "rescue:stage_run_reopen",
        "rescue:stage_run_note_review",
        "rescue:stage_run_inspection_confirm",
        "rescue:stage_run_judge_simulation",
        "rescue:stage_technical_challenge",
        "soccer:ranking_overall",
        "soccer:ranking_matches",
        "soccer:ranking_documents",
        "rescue:ranking_overall",
        "rescue:ranking_runs",
        "rescue:ranking_documents",
        "soccer:ranking_interviews",
        "rescue:ranking_interviews",
        "rescue:ranking_graph_edit",
        "soccer:ranking_graph_edit",
        "interviews:assignments",
        "interviews:schedule",
        "interviews:templates",
        "interviews:template_new",
        "interviews:template_edit",
        "interviews:template_delete",
        "interviews:interview_add",
        "interviews:interview_edit",
        "interviews:interview_delete",
        "interviews:score_reopen",
        "interviews:conflict_clear",
        "interviews:score_save",
        "interviews:score_submit",
        "interviews:score_conflict",
        "interviews:score_ask_reopen",
        "soccer:award_ranking_override",
        "soccer:award_ranking_gameplay_override",
        "soccer:final_ranking_publish",
        "soccer:place_override",
        "soccer:qualify_override",
        "tournament:referee_import",
        "tournament:referee_import_confirm",
        "tournament:person_create",
        "tournament:person_edit",
        "tournament:person_delete",
        "tournament:application_delete",
        "tournament:people_import",
        "tournament:people_import_confirm",
        "tournament:people_inline_assign",
        "tournament:role_create",
        "tournament:role_edit",
        "tournament:role_delete",
        "tournament:qualification_create",
        "tournament:qualification_edit",
        "tournament:qualification_delete",
        "tournament:calendar_paint",
        "tournament:calendar_move",
        "tournament:calendar_swap",
        "tournament:calendar_shift",
        "tournament:calendar_unplace",
        "tournament:calendar_importance",
        "tournament:calendar_resolve",
        "tournament:calendar_publish",
        "tournament:calendar_event_move",
        "tournament:calendar_reminders",
        "tournament:ical_link_create",
        "tournament:ical_link_rotate",
        "tournament:ical_link_revoke",
        "tournament:my_matches_calendar",
        "tournament:team_event_create",
        "tournament:event_categories",
        "tournament:event_category_delete",
        "tournament:contact_kinds",
        "tournament:contact_kind_delete",
        "tournament:badge_setup",
        "tournament:badge_kind_create",
        "tournament:badge_kind_edit",
        "tournament:badge_kind_delete",
        "tournament:custom_badge_create",
        "tournament:custom_badge_edit",
        "tournament:custom_badge_delete",
        "tournament:team_event_edit",
        "tournament:team_event_cancel",
        "tournament:team_event_reinstate",
        "tournament:team_event_discard",
        "tournament:team_event_take_back",
        "tournament:team_event_delete",
        "tournament:team_event_people",
        "tournament:team_event_publish",
        "soccer:match_schedule",
        "soccer:stage_schedule",
        "soccer:stage_rest_clashes",
        "soccer:stage_ripple",
        "soccer:stage_publish",
        "tournament:calendar_move_column",
    }
)

# ``allow_when_archived = True``: a POST that must keep working on an archived tournament.
ALLOWED = {
    "tournament:archive": "the archive switch itself: an organizer must be able to unarchive",
    "tournament:archive_delete_kept": "deletes what an archive kept while deleting personal data was switched off; refuses on a live tournament and writes nothing while the switch is off",
    "tournament:volunteer_form": 'answers "closed" itself on an archived tournament; a late request is refused under the lock',
    "tournament:volunteer_data": "a volunteer can still withdraw a consent answer; a new answer is not taken (test_consent_pages)",
    "soccer:match_code_redirect": "redirects an old match code to its number; writes nothing",
    "soccer:match_code_redirect_path": "redirects an old match code to its number; writes nothing",
    "soccer:dashboard_jump_to_match": "looks a match code up and redirects; writes nothing",
    "tournament:jump_search": "searches for the Ctrl K overlay; writes nothing",
    "tournament:venue_signs": "renders a PDF from the selected names and artwork without saving",
    "tournament:event_plan": "computes where calendar items would go; writes nothing",
    "tournament:event_probe": "computes the warnings of proposed calendar items; writes nothing",
    "tournament:team_badges_pdf": "renders a PDF of the picked badges; writes nothing",
    "tournament:people_badges_pdf": "renders a PDF of the picked badges; writes nothing",
}

# What each root-mounted route does to an archived tournament's data.
R_NONE = "touches no tournament data"
R_JOIN = (
    "a referee joins under the tournament row lock, which refuses an archived one (test_join_views)"
)
R_NEW = "creates a new tournament; there is no archived one to protect"
R_API = "referee API: refuses with 423 in MatchResultAPIView (tests below)"
R_LIVE_API = (
    "controller live feed: refuses with 423 in _ControllerView (soccer/tests); it takes no "
    "tournament lock, so one update sent while the host archives may still land. A result is "
    "only saved by a host, under the lock"
)
R_IMPORT = "CatiGoal: commit_plan raises ImportConflict (tests below)"
R_TELEMETRY = (
    "mail tracking: records opens/clicks of mail already sent, also for an archived "
    "tournament (open question, pinned below)"
)
R_PRIVACY = (
    "token link: opting out only removes consent and stays allowed when archived; switching "
    "on is refused in the view (tests in test_notifications_optin.py)"
)
R_DJANGO_ADMIN = "Django admin: deliberately not locked (open product decision in #213)"
R_DEBUG_MEDIA = "DEBUG-only file serving; reads only"

ROOT = {
    "healthz": R_NONE,
    "favicon": R_NONE,  # the static icon redirect
    "metrics": R_NONE,
    "core:backup_status": R_NONE,  # site-wide database backups, not tournament rows
    "core:backup_start": R_NONE,
    "core:home": R_NONE,
    "core:whats_new": R_NONE,
    "core:app_start": R_NONE,
    "accounts:login": R_NONE,
    "accounts:login_sent": R_NONE,
    "accounts:verify": R_NONE,
    "core:apply_sent": R_NONE,
    "core:apply_confirm": R_JOIN,  # posts to the volunteer form or the join page
    "accounts:logout": R_NONE,
    # "Run now" runs the scheduler's commands, which pass over live tournaments only.
    "core:mail_sending": R_NONE,
    # An archived tournament is not among the choices, and writing to one takes its lock
    # (core/enquiries/tests).
    "core:profile": R_NONE,  # your account's answers; an application keeps its own
    "core:contact": R_NONE,
    "core:question_list": R_NONE,
    "core:question_detail": R_NONE,
    "core:shortlink_list": R_NONE,
    "core:shortlink_create": R_NONE,  # site-wide short links, not tournament rows
    "core:shortlink_edit": R_NONE,
    "core:shortlink_delete": R_NONE,
    "core:shortlink_qr": R_NONE,
    "core:past_tournament_list": R_NONE,  # the site list, not tournament rows
    "core:past_tournament_create": R_NONE,
    "core:past_tournament_edit": R_NONE,
    "core:past_tournament_delete": R_NONE,
    "documents:types": R_NONE,  # the site template library, not tournament rows
    "documents:types_export": R_NONE,
    "documents:type_edit": R_NONE,
    "inspection:library": R_NONE,  # the site checklist library, not tournament rows
    "core:checkin_points": R_NONE,  # the site's default check-in points, not tournament rows
    "inspection:library_edit": R_NONE,
    "rescue_rules:library": R_NONE,  # the site Rescue rule set library, not tournament rows
    "rescue_rules:library_edit": R_NONE,
    "rescue_rules:library_copy": R_NONE,
    "rescue_judge_templates:library": R_NONE,  # the site judge screen template library
    "rescue_judge_templates:library_edit": R_NONE,
    "rescue_judge_templates:library_edit_data": R_NONE,
    "rescue_judge_templates:library_copy": R_NONE,
    "rescue_tiles:library": R_NONE,  # the site Line tile library, not tournament rows
    "rescue_tiles:library_edit": R_NONE,
    "rescue_tiles:library_copy": R_NONE,
    "rescue_tiles:library_new": R_NONE,
    "rescue_tiles:library_preview": R_NONE,
    "rescue_tiles:library_pdf": R_NONE,
    "rescue_elements:library": R_NONE,  # the site element type library, not tournament rows
    "rescue_elements:library_new": R_NONE,
    "rescue_elements:library_edit": R_NONE,
    "rescue_elements:library_copy": R_NONE,
    "rescue_public:home": R_NONE,  # the public map builders: no tournament, nothing stored
    "rescue_public:line": R_NONE,
    "rescue_public:maze": R_NONE,
    "rescue_public:cards": R_NONE,
    "rescue_public:check": R_NONE,
    "rescue_public:png": R_NONE,
    "rescue_public:targets_pdf": R_NONE,
    "documents:scoring_library": R_NONE,  # the site scoring graph library, not tournament rows
    "documents:scoring_library_edit": R_NONE,
    "documents:scoring_library_copy": R_NONE,
    "interviews:library": R_NONE,  # the site interview template library, not tournament rows
    "interviews:library_new": R_NONE,
    "interviews:library_edit": R_NONE,
    "interviews:library_delete": R_NONE,
    "interviews:library_copy": R_NONE,
    "documents:type_copy": R_NONE,
    "inspection:library_copy": R_NONE,
    "inspection:library_delete": R_NONE,
    "core:shortlink_redirect": R_NONE,
    "core:ical_feed": R_NONE,  # read-only; an archived tournament still serves its feed
    "referee_app_link": R_NONE,
    "android_assetlinks": R_NONE,
    "apple_app_site_association": R_NONE,
    "core:tournament_create": R_NEW,
    "core:catigoal_import": R_NONE,  # the preview parses and stashes the plan in the session
    "core:catigoal_import_confirm": R_IMPORT,
    "soccer_api:match_detail": R_NONE,
    "soccer_api:match_result": R_API,
    "soccer_api:match_conditions": R_API,
    "soccer_api:match_events": R_API,
    "live_api:events": R_LIVE_API,
    "live_api:matches": R_NONE,
    "live_api:team": R_LIVE_API,
    "core:mail_open": R_TELEMETRY,
    "core:mail_click": R_TELEMETRY,
    "core:notify_manage": R_PRIVACY,
    "core:notify_confirm": R_PRIVACY,
    "core:notify_follow": R_PRIVACY,
    "core:volunteer_list": R_NONE,  # the list and the code entry form; writes nothing
    "core:join": R_NONE,  # redirects to it
    "core:join_code": R_JOIN,
    "core:organizer_request_create": R_NONE,  # a request, not a tournament row
    "core:organizer_request_list": R_NONE,
    "core:organizer_request_review": R_NEW,  # approving creates a new tournament
    "core:script_catalog": R_NONE,
    "core:set_language": R_NONE,  # the visitor's own language, not tournament rows
    "core:sport_order": R_NONE,  # the user's own sidebar order, not tournament rows
    "core:jump": R_NONE,  # the user's own recent places, not tournament rows
}


def _root_rule(route) -> str | None:
    if route.pattern.startswith("admin/"):
        return R_DJANGO_ADMIN
    if route.pattern.startswith("^media/"):
        return R_DEBUG_MEDIA
    return ROOT.get(route.name)


def handled_methods(view) -> tuple[str, ...]:
    return (("get",) if hasattr(view, "get") else ()) + unsafe_methods(view)


# ---------------------------------------------------------------------------
# Completeness
# ---------------------------------------------------------------------------


def test_every_route_has_an_archive_rule():
    """A route nobody has classified for the archive lock fails here, by name."""
    problems = []
    tables = {"READ_ONLY": READ_ONLY, "LOCKED": LOCKED, "ALLOWED": set(ALLOWED)}
    for route in TOURNAMENT_ROUTES:
        homes = [label for label, names in tables.items() if route.name in names]
        if not homes:
            problems.append(
                f"{route.label}: not classified for the archive lock; add it to READ_ONLY, "
                "LOCKED or ALLOWED in core/tests/test_archive_lock.py"
            )
            continue
        if len(homes) > 1:
            problems.append(f"{route.label}: listed in {' and '.join(homes)}")
        view = route.view
        if view is None:
            problems.append(f"{route.label}: a function view; the archive lock cannot see it")
            continue
        unsafe = unsafe_methods(view)
        opted_out = getattr(view, "allow_when_archived", False)
        if homes == ["READ_ONLY"] and unsafe:
            problems.append(f"{route.label}: READ_ONLY but handles {', '.join(unsafe)}")
        if homes != ["READ_ONLY"] and not unsafe:
            problems.append(f"{route.label}: {homes[0]} but handles no unsafe method")
        if opted_out and homes != ["ALLOWED"]:
            problems.append(f"{route.label}: sets allow_when_archived but is not in ALLOWED")
        if homes == ["ALLOWED"] and not opted_out:
            problems.append(f"{route.label}: in ALLOWED but does not set allow_when_archived")
        if unsafe and not issubclass(
            view, (RoleRequiredMixin, PublicOrMemberMixin, TeamPortalMixin)
        ):
            problems.append(f"{route.label}: handles {', '.join(unsafe)} outside every lock point")
    for route in GLOBAL_ROUTES:
        if _root_rule(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from ROOT")
    names = {r.name for r in TOURNAMENT_ROUTES}
    for label, table in tables.items():
        problems += [f"{label} names no route: {n}" for n in sorted(set(table) - names)]
    problems += [
        f"ROOT names no route: {n}" for n in sorted(set(ROOT) - {r.name for r in GLOBAL_ROUTES})
    ]
    assert not problems, "\n" + "\n".join(problems)


def test_inventory_sees_the_whole_resolver():
    """Every app's routes are in the walk, the admin included, so none can slip past."""
    prefixes = {r.pattern.split("/", 1)[0] for r in GLOBAL_ROUTES}
    assert {"admin", "api", "accounts"} <= prefixes
    namespaces = {r.name.split(":", 1)[0] for r in TOURNAMENT_ROUTES}
    assert namespaces == {
        "tournament",
        "soccer",
        "rescue",
        "documents",
        "cabinet",
        "inspection",
        "interviews",
        "onstage",
        "portal",
    }
    assert sum(r.pattern.startswith("admin/") for r in GLOBAL_ROUTES) > 20


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

LOCKED_423 = "423 Locked"


def observe(response):
    return LOCKED_423 if response.status_code == 423 else observed_outcome(response)


def set_public(tournament, public: bool):
    with unlogged_writes("test data: each route is tried on a public and a private tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(is_public=public)
    tournament.is_public = public


def archived_expected(route, caller, method: str, *, public: bool, sport, world):
    """The live tournament's answer, except that a write the caller got through to is 423.

    Public pages with a write run the view's own permission check for it before the lock
    (``PublicOrMemberMixin.check_write_permission``), so a visitor without the role keeps
    the page's 403/404 and only an authorised writer gets the 423.
    """
    method = method.upper()
    if route.name == "tournament:volunteer_form" and caller.anonymous and public:
        # Closed reads the same for everyone, so a visitor is told before signing in.
        return Outcome.NOT_FOUND
    if method == "GET" or route.name in ALLOWED:
        return expected_outcome(route, caller, method, public=public, sport=sport, world=world)
    gate = _gate_outcome(route, caller, method, public=public, sport=sport, world=world)
    return LOCKED_423 if gate is Outcome.ALLOW else gate


# Who writes through the route in the sanity checks: the first caller the gate lets in.
_WRITERS = ("host", "superuser", "assigned_referee", "reviewer_row", *CALLERS)


def _international_approver(world) -> Client:
    """The Cvent registration page's writer: an international approver of an international
    tournament (``core.people.registration.works_cases``), which no world caller is. An approved
    volunteer, so the private tournament is theirs to see."""
    tournament = world.tournament
    with unlogged_writes("test data: the Cvent page opens only in an international tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(approval_mode=ApprovalMode.INTERNATIONAL)
        group = ApprovalGroup.objects.create(
            tournament=tournament, name="International", side=Side.INTERNATIONAL
        )
        user = UserFactory()
        PersonFactory(tournament=tournament, user=user, status=Person.Status.APPROVED)
        ApprovalGroupMember.objects.create(group=group, user=user)
    client = Client(raise_request_exception=False)
    client.force_login(user)
    return client


def _international_host(world) -> Client:
    """The visa letters page's writer: an organizer of an international tournament."""
    with unlogged_writes("test data: visa letters are only in an international tournament"):
        Tournament.objects.filter(pk=world.tournament.pk).update(
            approval_mode=ApprovalMode.INTERNATIONAL
        )
    return new_client("host", world)


# Routes no world caller may write to, with the writer the sanity checks use instead.
OWN_WRITERS = {
    "tournament:registration": _international_approver,
    "tournament:visa_letters": _international_host,
}


def writer_for(route, method: str, sport, world) -> str:
    for kind in _WRITERS:
        gate = _gate_outcome(
            route, CALLERS[kind], method.upper(), public=False, sport=sport, world=world
        )
        if gate is Outcome.ALLOW:
            return kind
    raise AssertionError(f"{route.label}: no caller may {method.upper()} here")


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


# Known gaps, by test id: each must keep failing until fixed (strict), then come off.
GAPS: dict[str, str] = {}


def _cases():
    for route in TOURNAMENT_ROUTES:
        if route.view is None:
            continue  # test_every_route_has_an_archive_rule names it
        for sport in route.sports:
            for method in handled_methods(route.view):
                league = f"-{sport}" if len(route.sports) > 1 else ""
                case_id = f"{route.name}{league}-{method}"
                marks = (
                    [pytest.mark.xfail(strict=True, reason=GAPS[case_id])]
                    if case_id in GAPS
                    else []
                )
                yield pytest.param(route, sport, method, id=case_id, marks=marks)


@pytest.mark.parametrize(("route", "sport", "method"), list(_cases()))
def test_route_on_an_archived_tournament(route, sport, method, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    # Teams no page has visited yet: a read that lazily creates their rows shows up.
    for league in world.league.values():
        TeamFactory(league=league)
    clients = {kind: new_client(kind, world) for kind in CALLERS}
    set_archived(world.tournament, True)
    url = url_for(route, route_kwargs(route, world, sport))

    wrong = []
    for public in (False, True):
        set_public(world.tournament, public)
        snapshot = Snapshot(tmp_path)
        for kind, client in clients.items():
            want = archived_expected(
                route, CALLERS[kind], method, public=public, sport=sport, world=world
            )
            response = request(client, method, url)
            if note := crash_note(client, response):
                wrong.append(f"{kind} ({'public' if public else 'private'}): {note}")
                continue
            got = observe(response)
            if got != want:
                wrong.append(
                    f"{kind} ({'public' if public else 'private'}): expected "
                    f"{getattr(want, 'name', want)}, got {getattr(got, 'name', got)} "
                    f"({response.status_code})"
                )
            if got == LOCKED_423 and b"Changes are locked" not in response.content:
                wrong.append(f"{kind}: the 423 is not the archived page")
        wrong += [f"wrote ({'public' if public else 'private'}): {c}" for c in snapshot.changes()]
    assert not wrong, f"{method.upper()} {url} on an archived tournament:\n" + "\n".join(wrong)

    if method == "get" or route.name in ALLOWED:
        return

    set_public(world.tournament, False)
    if route.name in OWN_WRITERS:
        writer = OWN_WRITERS[route.name](world)
    else:
        writer = clients[writer_for(route, method, sport, world)]
    snapshot = Snapshot(tmp_path)
    response = request(writer, method, url, HTTP_ACCEPT="application/json")
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    assert snapshot.changes() == []

    set_archived(world.tournament, False)
    response = send(writer, method, url)
    assert response.status_code != 423, f"{method.upper()} {url} is locked on a live tournament"
    assert crash_note(writer, response) is None, crash_note(writer, response)


DOCUMENT_NAMESPACES = ("documents:", "cabinet:", "portal:")


def test_archived_tournament_refuses_document_writes():
    """Every write route of the documents app (documents, Cabinet, portal) is in the
    sweep above, which answers 423 for each one on an archived tournament and proves the lock
    guards its write on a live one. Here: none of them is left out or opted out."""
    swept = {(p.values[0].name, p.values[2]) for p in _cases()}
    missing, opted_out = [], []
    for route in TOURNAMENT_ROUTES:
        if not route.name.startswith(DOCUMENT_NAMESPACES) or route.view is None:
            continue
        for method in unsafe_methods(route.view):
            if (route.name, method) not in swept:
                missing.append(f"{method.upper()} {route.name}")
            if route.name in ALLOWED:
                opted_out.append(route.name)
    assert not missing and not opted_out, f"unswept: {missing}, opted out: {opted_out}"
    assert any(name.startswith("documents:") for name, _ in swept)


INSPECTION_WRITE_NAMES = (
    "inspection:",
    "soccer:inspection_",
    "soccer:match_inspection_confirm",
    "soccer:robot_module_",
    "rescue:stage_run_inspection_confirm",
)


def _inspection_posts():
    for route in TOURNAMENT_ROUTES:
        if route.view is None or not route.name.startswith(INSPECTION_WRITE_NAMES):
            continue
        for method in unsafe_methods(route.view):
            yield pytest.param(route.name, method, id=f"{route.name}-{method}")


@pytest.mark.parametrize(("name", "method"), list(_inspection_posts()))
def test_archived_inspection_posts_423(name, method):
    """Every inspection write (hub tabs, checklist editor, setup, team page, photos, module
    attach, condition confirm at a match or run) is in the archive sweep, is locked, and is
    not opted out: ``test_route_on_an_archived_tournament`` answers its 423 and checks that
    nothing is written, and its GET pages keep answering."""
    swept = {(p.values[0].name, p.values[2]) for p in _cases()}
    assert (name, method) in swept
    assert name in LOCKED and name not in ALLOWED


def test_the_inspection_write_routes_are_all_found():
    names = {p.values[0] for p in _inspection_posts()}
    assert {
        "inspection:checklists",
        "inspection:checklist_edit",
        "inspection:setup",
        "inspection:team",
        "inspection:photo_upload",
        "inspection:photo_delete",
        "soccer:match_inspection_confirm",
        "rescue:stage_run_inspection_confirm",
    } <= names
