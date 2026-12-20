"""The access matrix declarations: which caller each tournament and root route admits."""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.people.approval_models import ApprovalMode
from core.roles import ROLES, Cap, Sport

if TYPE_CHECKING:
    from core.tests.access_matrix_helpers import Caller, Route, World

SOCCER, RESCUE, ONSTAGE = Sport.SOCCER.value, Sport.RESCUE.value, Sport.ONSTAGE.value


class Outcome(enum.Enum):
    ALLOW = "allowed (not 403 / 404 / login redirect)"
    FORBIDDEN = "403"
    NOT_FOUND = "404"
    LOGIN = "redirect to the login page"


# ---------------------------------------------------------------------------
# The declarations
# ---------------------------------------------------------------------------
# Shared-looking league views that only work on soccer leagues (a rescue league 404s for a host
# too, and has its own ``rescue:stage_create``); the matrix does not point them at rescue.
SOCCER_ONLY = frozenset(
    {
        "tournament:stage_apply_suggestion",
        "tournament:stage_edit",
        "tournament:stage_delete",
        "documents:reset",  # only a document made from a template has something to reset
    }
)


# Routes whose league is the one the object (an event block) belongs to, not one in the URL.
BLOCK_OWNER_ROUTES: frozenset[str] = frozenset()

# The team inspection page and what it posts: the league is the team's. They run on soccer only
# (the world's rescue league has no inspection setup, the one photo is a soccer robot's); the
# rescue side is tested in inspection/tests/test_team_page.py.
TEAM_PAGE_ROUTES = frozenset(
    {
        "inspection:team",
        "inspection:robot_clear",
        "inspection:robot_rename",
        "inspection:photo_upload",
    }
)
TEAM_PHOTO_ROUTES = frozenset({"inspection:photo_image", "inspection:photo_delete"})
# The Interviews page's organizer routes (``interviews.hub.InterviewsScopeMixin``).
INTERVIEW_ORGANIZER_ROUTES = (
    "hub",
    "assignments",
    "status",
    "schedule",
    "templates",
    "template_new",
    "template_edit",
    "template_delete",
    "interview_add",
    "interview_edit",
    "interview_delete",
    "team",
    "score_reopen",
    "conflict_clear",
)
# The ones that name an interview: the world's is soccer's, the rescue committee's is not found.
INTERVIEW_PK_ROUTES = frozenset(
    f"interviews:{name}"
    for name in ("interview_edit", "interview_delete", "team", "score_reopen", "conflict_clear")
)


@dataclass(frozen=True)
class CapabilityRule:
    """Reviewed route policy, independent of the view declaration being tested."""

    get: Cap
    scope: str | None = "league"  # URL/object league, a fixed sport, or tournament-wide
    post: Cap | None = None

    def cap(self, method: str) -> Cap:
        return self.get if method == "GET" else (self.post or self.get)


# Pin every capability route: changing a view must not change its own expected access.
# Keep these literal policies separate from required_caps / capability_sport on the views.
JUDGE_PAGES = (  # the url names after ``stage_run_judge_`` (a name split here is not a list for ruff)
    "start scoring review map_png team_photo robot_photo draft preview "
    "advance no_show sign unsign_captain submit"
)
CAPABILITIES = {
    "tournament:edit": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:schedule_settings": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:notification_settings": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:notification_welcome": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:notification_log": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:notification_lookup": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:calendar": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:calendar_paint": CapabilityRule(Cap.TOURNAMENT_FIELDS_MANAGE, None),
    # The calendar page's JSON: its data, the drag marks and the writes. Each write also checks
    # the league (matches) or who may edit the event, tested in soccer/tests/test_calendar_moves.py.
    "tournament:calendar_data": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:audience_preview": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:calendar_marks": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_move": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_swap": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_shift": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_unplace": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_importance": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_resolve": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_publish": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_publish_preview": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_event_move": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:calendar_reminders": CapabilityRule(
        Cap.SCHEDULE_VIEW, None, post=Cap.SCHEDULE_EDIT
    ),
    "tournament:ical_links": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:ical_link_create": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    # A link's own league decides (the whole-event link: hosts only, tested in test_ical_export.py).
    "tournament:ical_link_rotate": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:ical_link_revoke": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:team_event_list": CapabilityRule(Cap.SCHEDULE_VIEW, None, post=Cap.SCHEDULE_EDIT),
    "tournament:team_event_create": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:event_categories": CapabilityRule(
        Cap.SCHEDULE_VIEW, None, post=Cap.TOURNAMENT_SETTINGS
    ),
    "tournament:event_category_delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:badge_setup": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:badge_sample": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:badge_kind_create": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:badge_kind_edit": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:badge_kind_delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:custom_badge_create": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:custom_badge_edit": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:custom_badge_delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:contact_kinds": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:contact_kind_delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:team_event_people": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:event_plan": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:event_probe": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_publish": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    # Anyone who may schedule some league may change an event (the one for the whole competition:
    # hosts only; a league they cannot schedule asks for a confirmation), tested in
    # test_calendar_events.py.
    "tournament:team_event_edit": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_cancel": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_reinstate": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_discard": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_take_back": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:team_event_delete": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:archive": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:export": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:visibility": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_leagues": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_days": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_plans": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_people": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_review": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_venue": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_move": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_breaks_add": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "inspection:setup": CapabilityRule(Cap.LEAGUE_CONFIGURE, None),
    "tournament:notification_reminders": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:setup_reminders": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:team_reminders": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:join_link_create": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_action": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_new": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_link_edit": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:todo_dismiss": CapabilityRule(Cap.LEAGUE_CONFIGURE, None),
    "tournament:todo_restore": CapabilityRule(Cap.LEAGUE_CONFIGURE, None),
    "tournament:catigoal_refresh": CapabilityRule(Cap.TOURNAMENT_CATIGOAL_REFRESH, None),
    "tournament:league_create": CapabilityRule(Cap.TOURNAMENT_LEAGUES_MANAGE, None),
    "tournament:league_select": CapabilityRule(Cap.TOURNAMENT_LEAGUES_MANAGE, None),
    "tournament:league_reorder": CapabilityRule(Cap.TOURNAMENT_LEAGUES_MANAGE, None),
    "tournament:league_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:league_delete": CapabilityRule(Cap.TOURNAMENT_LEAGUES_MANAGE, "league"),
    "tournament:stage_apply_suggestion": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_reorder": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_create": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_populate_from_source": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_bulk_update": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_withdraw": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:entry_activate": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_unfreeze": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_generate_fixtures_confirm": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:stage_plan_fixtures_confirm": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:stage_next_round": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:stage_next_round_confirm": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:stage_autoplace_confirm": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:stage_autoplace_report": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:team_create": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_withdraw": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_confirm": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_template": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_example": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:field_types": CapabilityRule(Cap.TOURNAMENT_FIELDS_MANAGE, None),
    "tournament:field_type_delete": CapabilityRule(Cap.TOURNAMENT_FIELDS_MANAGE, None),
    "tournament:venue_signs": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:league_standings_pdf": CapabilityRule(Cap.TOURNAMENT_SETTINGS, "league"),
    "tournament:overall_standings_pdf": CapabilityRule(Cap.TOURNAMENT_SETTINGS, "league"),
    "tournament:stage_standings_pdf": CapabilityRule(Cap.TOURNAMENT_SETTINGS, "league"),
    "tournament:stage_series": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "tournament:join_link_settings": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:join_warning_done": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    # The Fields & rooms page: who sees the schedule opens it; each save checks the location.
    "tournament:locations": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    # Add fields: the same gate; a caller who may add nothing is refused in the view.
    "tournament:locations_add": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    # The old Fields pages redirect there, behind the same gate.
    "tournament:locations_old": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "rescue:fields_old": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    # The calendar grid's size, kept per user (a POST from the calendar page).
    "tournament:calendar_grid_size": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "soccer:referee_plan": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "soccer:referee_plan_preview": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "soccer:referee_plan_apply": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_plan_settings": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import_template": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import_confirm": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_edit": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_past_events": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:calendar_referees": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:calendar_referees_paint": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_conflict_reason": CapabilityRule(
        Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS, SOCCER
    ),
    "tournament:applications": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_approved": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_declined": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_held": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:join_links": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    # Hosts and the committees; a committee manages the rows of its own leagues only.
    "tournament:screens": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_ready_public": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_create": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_edit": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_delete": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_group_create": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_group_edit": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_group_delete": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_config_create": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_config_edit": CapabilityRule(Cap.SCREENS_MANAGE, None),
    "tournament:screen_config_delete": CapabilityRule(Cap.SCREENS_MANAGE, None),
    # Everyone: a sport's committee sees and adds its own sport's people; adding and removing
    # organizers is the POST.
    "tournament:people": CapabilityRule(
        Cap.VOLUNTEERS_MANAGE, None, post=Cap.TOURNAMENT_HOSTS_MANAGE
    ),
    # The PDF of the picked badges: the same rows as the GET (a committee's own sport).
    "tournament:people_badges_pdf": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:person_create": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:people_inline_assign": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:activity": CapabilityRule(Cap.TOURNAMENT_ACTIVITY_VIEW, None),
    "tournament:activity_csv": CapabilityRule(Cap.TOURNAMENT_ACTIVITY_VIEW, None),
    "tournament:mail_compose": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_recipients": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_template_save_text": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    "tournament:mail_sent_log": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_outgoing": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_drafts": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_draft_delete": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_outgoing_action": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_detail": CapabilityRule(Cap.MAIL_SEND, None),
    "tournament:mail_template_list": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    "tournament:mail_template_create": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    "tournament:mail_template_save_as": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    "tournament:mail_template_edit": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    "tournament:mail_template_delete": CapabilityRule(Cap.MAIL_TEMPLATES_MANAGE, None),
    **{
        f"tournament:{name}": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
        for name in (
            "person_delete",
            "application_delete",
            "people_import",
            "people_import_confirm",
            "people_import_template",
            "role_create",
            "role_delete",
            "qualifications",
            "qualification_create",
            "qualification_edit",
            "qualification_delete",
            "past_event_create",
            "past_event_edit",
            "past_event_delete",
            "applications_settings",
        )
    },
    "tournament:applications_rules": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_groups": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:applications_remind_drafts": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_drafts": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_mail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:applications_mail_detail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    # Enquiries: the list and one enquiry for whoever manages volunteers (which ones they see:
    # core/enquiries/tests/test_access.py); naming the mailbox is the organizers'.
    "tournament:mail_enquiries": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:mail_enquiry_detail": CapabilityRule(Cap.VOLUNTEERS_MANAGE, None),
    "tournament:mail_enquiry_mailbox": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "soccer:results_entry": CapabilityRule(Cap.RESULTS_ENTER, SOCCER),
    "soccer:match_result_json": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "soccer:match_entry_row": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "soccer:match_note_review": CapabilityRule(Cap.RESULTS_CORRECT, "league"),
    "soccer:match_reopen": CapabilityRule(Cap.RESULTS_CORRECT, "league"),
    "soccer:match_reopen_confirm": CapabilityRule(Cap.RESULTS_CORRECT, "league"),
    "inspection:checklists": CapabilityRule(Cap.LEAGUE_CONFIGURE, None),
    "inspection:checklist_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, None),
    # The team page and its photos are shared by both sports; the capability is read in the team's league.
    "inspection:team": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "inspection:robot_clear": CapabilityRule(Cap.INSPECTION_OVERRIDE, "league"),
    "inspection:robot_rename": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "inspection:photo_upload": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "inspection:photo_image": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "inspection:photo_delete": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "soccer:inspection_surplus_robots": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    # The Interviews page and its editors: interviews.configure in a sport with interviews.
    **{
        f"interviews:{name}": CapabilityRule(Cap.INTERVIEWS_CONFIGURE, None)
        for name in INTERVIEW_ORGANIZER_ROUTES
    },
    "soccer:ranking_interviews": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "rescue:ranking_interviews": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "soccer:robot_module_register": CapabilityRule(Cap.SOCCER_MODULES_MANAGE, "league"),
    "soccer:robot_module_attach": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "soccer:robot_module_detach": CapabilityRule(Cap.INSPECTION_RECORD, "league"),
    "soccer:stage_progress": CapabilityRule(Cap.SCHEDULE_VIEW, "league"),
    "tournament:stage_continue_checks": CapabilityRule(Cap.SCHEDULE_VIEW, "league"),
    "soccer:advance_confirm": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_preview": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_report": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_teams": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:place_override": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:qualify_override": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_seeding": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_pairings": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_generate": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:advance_placement": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:match_schedule": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:stage_schedule": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:stage_rest_clashes": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:stage_ripple": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:stage_publish": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "tournament:calendar_move_column": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "soccer:modules": CapabilityRule(Cap.INSPECTION_RECORD, SOCCER, post=Cap.SOCCER_MODULES_MANAGE),
    "tournament:setup_modules": CapabilityRule(
        Cap.INSPECTION_RECORD, SOCCER, post=Cap.SOCCER_MODULES_MANAGE
    ),
    "soccer:module_edit": CapabilityRule(Cap.SOCCER_MODULES_MANAGE, SOCCER),
    "soccer:module_delete": CapabilityRule(Cap.SOCCER_MODULES_MANAGE, SOCCER),
    "soccer:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, SOCCER),
    "rescue:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, RESCUE),
    "onstage:people": CapabilityRule(Cap.VOLUNTEERS_MANAGE, ONSTAGE),
    "rescue:rule_set_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_rules": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_rescore": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_judge_screen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_judge_screen_data": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_element_types": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_element_type_new": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_element_type_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:map_tiles": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:map_tile_new": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:map_tile_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:map_tile_preview": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "cabinet:browse": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "cabinet:everyone": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "cabinet:sport": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "cabinet:league": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "cabinet:team": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "cabinet:file": CapabilityRule(Cap.TEAM_RESOURCES, None),
    "documents:hub": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:submissions": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:reviewers": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:answers": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:import_teams": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:tournament_types": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:tournament_type_edit": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:tournament_type_update": CapabilityRule(Cap.DOCS_CONFIGURE, None),
    "documents:settings": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:files": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:add": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:add_files": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:delete": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:review_reopen": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:review_overview": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:review_clear_conflict": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:reset": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "documents:teams": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "soccer:award_ranking_override": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "soccer:award_ranking_gameplay_override": CapabilityRule(Cap.DOCS_CONFIGURE, "league"),
    "soccer:final_ranking_publish": CapabilityRule(Cap.SCHEDULE_EDIT, "league"),
    "soccer:ranking_overall": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "soccer:ranking_matches": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "soccer:ranking_documents": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "rescue:ranking_overall": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:ranking_graph": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "soccer:ranking_graph": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "rescue:ranking_graph_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "soccer:ranking_graph_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, SOCCER),
    "rescue:ranking_runs": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:ranking_documents": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:stage_create": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_status": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_maps": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_editor": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_check": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_check_tick": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_ready": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_export": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_png": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_targets_pdf": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_import": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_runs": CapabilityRule(Cap.SCHEDULE_VIEW, "league", post=Cap.SCHEDULE_EDIT),
    "rescue:stage_run": CapabilityRule(Cap.SCHEDULE_VIEW, "league", post=Cap.SCHEDULE_EDIT),
    "rescue:stage_ranking": CapabilityRule(Cap.RANKING_VIEW, "league"),
    "rescue:stage_ranking_print": CapabilityRule(Cap.RANKING_VIEW, "league"),
    "rescue:stage_run_edit": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_technical_challenge": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_map_save_as": CapabilityRule(Cap.TOURNAMENT_MAPS_COPY, "league"),
    "rescue:stage_maps_pdf": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    # The judge pages of a Line or Maze run (the seated judge gets in too: judge_views tests).
    **{
        f"rescue:stage_run_judge_{name}": CapabilityRule(Cap.RESULTS_ENTER, "league")
        for name in JUDGE_PAGES.split()
    },
    "rescue:stage_run_reopen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_run_judge": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_run_judge_simulation": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_run_judge_maze": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_run_inspection_confirm": CapabilityRule(Cap.RESULTS_ENTER, "league"),
}


# The public keep-list: pages anyone who may see the tournament opens: anyone on a public one, a
# person linked to a private one (Caller.sees). Must match core.mixins.PUBLIC_PAGES.
PUBLIC = frozenset(
    {
        "tournament:dashboard",
        "tournament:league_detail",
        "tournament:venue_screen",
        "tournament:saved_screen",
        "tournament:show_display",
        "tournament:public_calendar",
        "tournament:team_schedule",
        "tournament:team_follow",
        "soccer:next_matches",
        "soccer:league_next_matches",
        "soccer:schedule",
        "soccer:league_standings",
        "rescue:landing",
        "onstage:landing",
        "soccer:landing",
        "tournament:contact",
    }
)

# The other PublicOrMemberMixin pages: for people linked to the tournament (a role, a referee or
# reviewer record, ...: Caller.linked) whether it is public or not; the public gets a 404
# (user decision 2026-11-19).
MEMBERS = frozenset(
    {
        "tournament:league_list",
        "tournament:entry_list",
        "tournament:team_list",
        "tournament:team_list_all",
        "tournament:team_badges_pdf",
        "tournament:referee_list",
        "tournament:referee_detail",
        "tournament:referee_matches",
        "rescue:stage",
        "soccer:stage_standings",
    }
)

# Query strings a route is also requested with, beside its bare address: a choice made in the
# address (the venue screen's leagues and mode) must never let more callers in. ``{soccer}`` and
# ``{rescue}`` stand for the world's leagues of that sport.
QUERIES: dict[str, tuple[str, ...]] = {
    "tournament:venue_screen": (
        "mode=rotate&leagues={soccer},{rescue}",
        "mode=combined&leagues={soccer}",
    ),
}

# PublicOrMemberMixin pages whose POST is gated inline on a capability in the page's league
# (they do not use ``required_caps``). Anyone lacking it, a visitor included, gets a 403 (or the
# 404 of a closed page). A value may be
# ``(cap, sport)`` when the cap is read in one sport.
PUBLIC_POST: dict[str, Cap | tuple[Cap, str]] = {
    # The PDF of the Teams badges: contact names, in the leagues where the caller reads them.
    "tournament:team_badges_pdf": Cap.TEAMS_PII_VIEW,
}

# Views that, once the gate lets a caller in, look up an object named in the POST body and 404
# when an empty POST names none. For them "allowed" is a 404 on POST; a denied caller still sees
# the gate's own 403 / login redirect, so the two stay apart.
EMPTY_POST_404 = frozenset(
    {
        "inspection:team",  # robot
        "inspection:robot_clear",  # robot
        "inspection:robot_rename",  # robot
        "documents:teams",  # team_pk
        "documents:review_reopen",  # reviewer
        "documents:review_clear_conflict",  # reviewer
        "documents:reviewers",  # action
        "documents:hub",  # action
        "soccer:ranking_overall",  # action
        "soccer:ranking_matches",  # action
        "soccer:ranking_documents",  # action
        "rescue:ranking_overall",  # action
        "rescue:ranking_runs",  # action
        "rescue:ranking_documents",  # action
        "soccer:ranking_interviews",  # action
        "rescue:ranking_interviews",  # action
        "rescue:stage_runs",  # action
        "interviews:assignments",  # action
        "interviews:templates",  # action
        "interviews:interview_add",  # league
        "interviews:score_reopen",  # interviewer
        "interviews:conflict_clear",  # interviewer
    }
)

# Capability views that, past the gate, 404 an object belonging to a sport where the caller lacks
# the capability (a committee only reads mail sent to teams of its sport). The world's one email
# goes to a soccer team.
OBJECT_SPORT_404 = {
    "tournament:mail_detail": (Cap.MAIL_SEND, SOCCER),
    # A template is edited by hosts and the committee of its own sport; the world's is soccer's.
    "documents:tournament_type_edit": (Cap.DOCS_CONFIGURE, SOCCER),
    "documents:tournament_type_update": (Cap.DOCS_CONFIGURE, SOCCER),
    "interviews:template_edit": (Cap.INTERVIEWS_CONFIGURE, SOCCER),
    "interviews:template_delete": (Cap.INTERVIEWS_CONFIGURE, SOCCER),
    **{name: (Cap.INTERVIEWS_CONFIGURE, SOCCER) for name in INTERVIEW_PK_ROUTES},
}
# The ones above that refuse the other sport's committee on a POST too (the mail detail takes none).
OBJECT_SPORT_404_ON_POST = frozenset(
    {
        "documents:tournament_type_edit",
        "documents:tournament_type_update",
        "interviews:template_edit",
        "interviews:template_delete",
        *INTERVIEW_PK_ROUTES,
    }
)

# Event pages whose per-event rule needs a league the caller may schedule (``can_edit_event``),
# past the gate that only asks for ``schedule.edit`` somewhere. The world's leagues are soccer's
# and rescue's, so a caller whose only schedule right is in another sport (OnStage) is refused.
NEEDS_SCHEDULABLE_LEAGUE = frozenset(
    {
        "tournament:team_event_edit",
        "tournament:team_event_cancel",
        "tournament:team_event_reinstate",
        "tournament:team_event_discard",
        "tournament:team_event_take_back",
        "tournament:team_event_delete",
    }
)

# The inspection and interviews hubs have no OnStage: past the gate, a caller whose only
# capability (league.configure, interviews.configure) is in another sport (OnStage) is refused.
# (The inspection hub's first tab is the exception above.)
HUB_SPORTS = (SOCCER, RESCUE)
NEEDS_HUB_SPORT = frozenset(
    {
        "inspection:checklists",
        "inspection:checklist_edit",
        "inspection:setup",
        *(f"interviews:{name}" for name in INTERVIEW_ORGANIZER_ROUTES),
    }
)

# Capability views whose gate is any of several capabilities, which a one-capability
# ``CapabilityRule`` cannot say, or that also check the object (a person's page, a role's
# sport): they are pinned by an EXCEPTIONS rule instead.
ANY_OF_CAPS = frozenset({"inspection:hub", "tournament:person_edit", "tournament:role_edit"})

# Saved-screen rows read by their id. The world's display shows a soccer and a rescue league, so
# past the gate it is a 404 for a caller who sets up screens in only one of those sports
# (core.views.screens.ScreenScope).
SCREEN_ROWS = frozenset(
    {
        "tournament:screen_edit",
        "tournament:screen_delete",
        "tournament:screen_group_edit",
        "tournament:screen_group_delete",
        "tournament:screen_config_edit",
        "tournament:screen_config_delete",
    }
)

# A folder for that sport's committee and hosts, or one for hosts only: past the gate, a caller
# without the capability in the object's sport gets a 403.
HOST_ONLY_403 = frozenset({"cabinet:everyone"})
# The sport is the object's: None means the league (or team) the route is run against; the world's
# one cabinet file is a rescue team's.
OBJECT_SPORT_403: dict[str, tuple[Cap, str | None]] = {
    "cabinet:sport": (Cap.TEAM_RESOURCES, None),
    "cabinet:league": (Cap.TEAM_RESOURCES, None),
    "cabinet:team": (Cap.TEAM_RESOURCES, None),
    "cabinet:file": (Cap.TEAM_RESOURCES, RESCUE),
}
# The same for writes only: reading a checklist of another sport (to copy or assign it) stays
# open, changing one does not. Taking back a calendar item stays with the leagues the caller
# schedules, as publishing does (an item of another league is edited with a confirmation only).
OBJECT_SPORT_403_ON_POST: dict[str, tuple[Cap, str | None]] = {
    "inspection:checklist_edit": (Cap.LEAGUE_CONFIGURE, None),
    "tournament:team_event_take_back": (Cap.SCHEDULE_EDIT, None),
}

# Views whose URL carries a credential (a key or a signed-in team) instead of a role: no
# visibility check, identical for every caller. A wrong credential is a 404.
TOKEN: frozenset[str] = frozenset({"documents:answer_image"})

# A team's own pages: signed in as a contact of the team, or staff who may view as team. A
# visitor goes to the sign-in page (on a private tournament too: the tournament is not what
# opens them); anyone else is told the team is not there. The matrix has no team contacts: it
# asks the staff, and ``test_portal.py`` asks the contacts.
PORTAL = frozenset(
    {
        "portal:home",
        "portal:calendar",
        "portal:documents",
        "portal:files",
        "portal:calendar_data",
        "portal:cabinet_file",
        "portal:document",
        "portal:document_upload_image",
        "portal:answer",
        "portal:answer_file",
        "portal:answer_file_remove",
        "portal:submit",
        "portal:share",
        "portal:autosave_setting",
    }
)
PORTAL_RESCUE_ONLY = frozenset({"portal:cabinet_file"})
VIEW_AS_TEAM_CAPS = frozenset({Cap.TEAM_RESOURCES, Cap.DOCS_CONFIGURE})


@dataclass(frozen=True)
class Rule:
    """Who gets past a view whose gate is not a plain ``required_caps``."""

    allows: Callable[[Caller, World], bool]
    why: str
    denied: Outcome = Outcome.FORBIDDEN
    get_only: bool = False  # the gate sits in get(); there is no post(), so POST answers 405
    # Past the gate the view refuses a caller not assigned to the object (the world assigns
    # nobody): every method the view handles is a 403, the others a 405.
    assigned_only: bool = False
    # One name, a gate per sport of the league it is run in; ``allows`` is then unused.
    by_sport: dict[str, Callable[[Caller, World], bool]] | None = None


def _holds(caller, cap, sport):
    return cap in caller.caps(sport)


def _can_edit_match(caller, world):
    return _holds(caller, Cap.RESULTS_ENTER, SOCCER) or caller.assigned_referee


def _reviews_or_configures_docs(sport):
    return lambda caller, world: bool(caller.caps(sport) & {Cap.DOCS_CONFIGURE, Cap.DOCS_REVIEW})


_DOCS = Rule(
    _reviews_or_configures_docs(RESCUE),
    "documents.configure or documents.review in the document's league",
    by_sport={
        RESCUE: _reviews_or_configures_docs(RESCUE),
        SOCCER: _reviews_or_configures_docs(SOCCER),
    },
)
_REVIEWER_ROW = Rule(
    lambda caller, world: caller.reviewer_rows,
    "a reviewer row in the document's league (an organizer who does not review is refused)",
    by_sport={
        RESCUE: lambda caller, world: caller.reviewer_rows,
        SOCCER: lambda caller, world: caller.soccer_reviewer_rows,
    },
)
_REFEREE_ASSIGN = Rule(
    lambda c, w: _holds(c, Cap.REFEREES_MANAGE, SOCCER),
    "referees.manage in the match's league (view overrides has_required_role)",
)
_MATCH_EDIT = Rule(
    _can_edit_match, "results.enter in the match's league, or an active referee of this match"
)
_INSPECTION_HUB = Rule(
    lambda c, w: (
        c.everything
        or any(
            cap in c.caps(sp)
            for sp in HUB_SPORTS
            for cap in (Cap.LEAGUE_CONFIGURE, Cap.INSPECTION_RECORD)
        )
    ),
    "league.configure or inspection.record in a league of a sport with inspection (not OnStage)",
)


def _approves_soccer(c, w):
    return Cap.TOURNAMENT_SETTINGS in c.caps(SOCCER) or Cap.VOLUNTEERS_MANAGE in c.caps(SOCCER)


_APPLICATION_DECIDER = Rule(
    lambda c, w: (
        (
            w.tournament.volunteers_may_decide_requests
            and any(ROLES[key].sport == SOCCER for key in c.roles)
        )
        or _approves_soccer(c, w)
    ),
    "organizers, the soccer committee (the world's request offers to referee, so it is a "
    "soccer application) or a volunteer holding a soccer role (Ruling AW); other volunteers "
    "are tested in test_applications.py",
)
_APPLICATION_APPROVER = Rule(
    _approves_soccer,
    "the approvers of the world's soccer application: organizers and the soccer committee. A "
    "volunteer who decides as a peer neither comments nor handles the rejection notice; "
    "approval group members are tested in test_application_comments.py",
)


def _junior_exec(c, w):
    """A junior execs group counts only in international mode (``core.people.role_edit``)."""
    return c.junior_exec and w.tournament.approval_mode == ApprovalMode.INTERNATIONAL


def _manages_some_sport(c, w):
    return (
        c.everything
        or any(_holds(c, Cap.VOLUNTEERS_MANAGE, sp) for sp in (SOCCER, RESCUE, ONSTAGE))
        or _junior_exec(c, w)
    )


def _manages_role_sport(c, w):
    sport = w.volunteer_role.sport
    return (
        c.everything
        or (bool(sport) and _holds(c, Cap.VOLUNTEERS_MANAGE, sport))
        or _junior_exec(c, w)
    )


EXCEPTIONS: dict[str, Rule] = {
    "tournament:roles": Rule(
        _manages_some_sport,
        "volunteers.manage in some sport: an organizer, or a committee of a sport (the page lists "
        "every role; committees edit only their sport's); and the junior execs in international "
        "mode, which the world's tournament is not in (test_role_rules.py has that case)",
    ),
    "tournament:role_permissions": Rule(
        _manages_some_sport,
        "volunteers.manage in some sport, like the Roles tab beside it",
    ),
    "tournament:role_edit": Rule(
        _manages_role_sport,
        "volunteers.manage in the role's sport: an organizer, or that sport's committee; the "
        "world's role has no sport, so only organizers pass; and the junior execs in "
        "international mode, which the world's tournament is not in",
    ),
    "soccer:dashboard_jump_to_match": Rule(
        lambda c, w: (
            _holds(c, Cap.RESULTS_ENTER, SOCCER)
            or _holds(c, Cap.RESULTS_ENTER, RESCUE)
            or "rescue.judge" in c.roles
        ),
        "Soccer or Rescue results staff, or a judge looking up their assigned run",
    ),
    "inspection:hub": _INSPECTION_HUB,
    "soccer:match_edit": _MATCH_EDIT,
    "soccer:match_referee_app": _MATCH_EDIT,
    "soccer:match_referee_app_revoke": _MATCH_EDIT,
    "soccer:match_inspection_confirm": _MATCH_EDIT,
    "soccer:match_referee_assign": _REFEREE_ASSIGN,
    "soccer:match_referee_remove": _REFEREE_ASSIGN,
    "soccer:match_referee_pin": _REFEREE_ASSIGN,
    "documents:review_team": _REVIEWER_ROW,
    "documents:review_file": _DOCS,
    "documents:review_save": _REVIEWER_ROW,
    "documents:review_submit": _REVIEWER_ROW,
    "documents:review_ask_reopen": _REVIEWER_ROW,
    "documents:review_conflict": _REVIEWER_ROW,
    "interviews:my_interviews": Rule(
        lambda c, w: (
            not c.everything
            and any(
                Cap.INTERVIEW_SCORE in c.caps(sp) and Cap.INTERVIEWS_CONFIGURE not in c.caps(sp)
                for sp in HUB_SPORTS
            )
        ),
        "interviews.score in a sport whose interviews the caller does not set up, or a team "
        "assigned (the world assigns nobody); 404 for everyone else",
        denied=Outcome.NOT_FOUND,
    ),
    **{
        f"interviews:{name}": Rule(
            lambda c, w: _holds(c, Cap.INTERVIEW_SCORE, SOCCER),
            "interviews.score in the interview's league (404 for anyone else), then assigned to "
            "the team (the world's interview is soccer's; interviews/tests cover the assigned "
            "interviewer)",
            assigned_only=True,
            denied=Outcome.NOT_FOUND,
        )
        for name in ("score", "score_save", "score_submit", "score_conflict", "score_ask_reopen")
    },
    "documents:my_reviews": Rule(
        lambda c, w: c.reviewer_rows or c.soccer_reviewer_rows,
        "the caller has a reviewer row in this tournament (404 for everyone else, hosts too)",
        denied=Outcome.NOT_FOUND,
    ),
    # Old /matches/<code>/... addresses: a redirect to the number form, which gates the page.
    "soccer:match_code_redirect": _MATCH_EDIT,
    "soccer:match_code_redirect_path": _MATCH_EDIT,
    "tournament:sidebar_pin": Rule(
        lambda c, w: True, "any signed-in user who can see this tournament, for their own sidebar"
    ),
    "tournament:my_matches": Rule(
        lambda c, w: c.referee_linked or "rescue.judge" in c.roles,
        "the caller is a referee or holds the Rescue judge role (404 for everyone else, organizers too)",
        denied=Outcome.NOT_FOUND,
        get_only=True,
    ),
    "tournament:my_notifications": Rule(
        # Hosts, staff and volunteers can run team events and manage their own event-email
        # opt-in. Contacts of teams and linked referees also pass; only linked referees appear
        # as separate callers in this matrix.
        lambda c, w: c.referee_linked or c.kind == "host" or bool(c.roles),
        "the caller is a team contact, linked referee, or an organizer/staff account eligible to run a calendar item",
    ),
    "tournament:my_matches_calendar": Rule(
        lambda c, w: c.referee_linked,
        "the caller is a referee of this tournament (404 for everyone else, organizers too)",
        denied=Outcome.NOT_FOUND,
    ),
    # The old "My matches" address: a redirect to My schedule, which gates the page, for whoever
    # sees the tournament.
    "tournament:my_matches_old": Rule(
        lambda c, w: True, "whoever sees the tournament: a redirect to My schedule, which gates it"
    ),
    "tournament:application_decide": _APPLICATION_DECIDER,
    "tournament:application_comment": _APPLICATION_APPROVER,
    "tournament:application_rejection": _APPLICATION_APPROVER,
    "tournament:people_peer_roles": Rule(
        lambda c, w: (
            (w.tournament.volunteers_may_decide_requests and any(ROLES[k].sport for k in c.roles))
            or any(
                {Cap.TOURNAMENT_SETTINGS, Cap.VOLUNTEERS_MANAGE} & c.caps(sport)
                for sport in (SOCCER, RESCUE, ONSTAGE)
            )
        ),
        "organizers, a committee, or a volunteer holding a role of a sport (Ruling AW); other "
        "volunteers and the take-back rule are tested in test_volunteer_peers.py",
    ),
    "tournament:volunteer_form": Rule(
        lambda c, w: (w.tournament.is_public and not w.tournament.is_archived) or c.referee_linked,
        "the tournament is public and not archived, or the caller already is its referee; else a "
        '404 "closed" page for all signed in, approved volunteers too (M01, #630; '
        "test_volunteer_form.py)",
        denied=Outcome.NOT_FOUND,
    ),
    "tournament:person_edit": Rule(
        lambda c, w: Cap.VOLUNTEERS_MANAGE in c.caps(None),
        "volunteers.manage in some sport, then the person must be one of the sports they manage "
        "(the world's person has none: any committee); core/tests/test_person_page.py",
    ),
    "tournament:volunteer_retract": Rule(
        lambda c, w: c.sees(w.tournament.is_public),
        "whoever can see the tournament: it only asks to retract the caller's own application, "
        "if any (a private tournament is a 404 for the rest; core/tests/test_retract.py)",
        denied=Outcome.NOT_FOUND,
    ),
    **{
        name: Rule(
            lambda c, w: c.sees(w.tournament.is_public),
            "whoever can see the tournament: the caller's own checklist, and a question of "
            "their own with or without an application (a private tournament is a 404 for the "
            "rest; core/tests/test_volunteer_checklist.py, core/enquiries/tests/test_ask.py)",
            denied=Outcome.NOT_FOUND,
        )
        for name in ("tournament:volunteer_checklist", "tournament:volunteer_ask")
    },
}

# Root-mounted routes: name -> how they are gated.
G_PUBLIC = "public"  # no gate
G_LOGOUT = "logout"  # POST signs out and goes to the login page; GET is a 405
G_SIGNED_IN = "signed in"  # any account; a visitor goes to the login page
G_REGION_ADMIN = "region admin"  # admin of some region, or a site admin
G_SITE_ADMIN = "site admin"  # superuser
G_DJANGO_ADMIN = "django admin"  # is_staff, framework-owned
G_API_TOKEN = "api token"  # Authorization: Bearer, never the session
G_DEBUG_MEDIA = "debug media"  # only mounted under DEBUG
# 404 unless the caller may decide that request; the world holds none, so signed-in is 404.
# The decide flow is tested in test_organizer_request_views.py.
G_REQUEST_DECIDER = "request decider"
# /join/<code>/ with the world's code: the form for any signed-in caller (a visitor signs in first).
G_JOIN_CODE = "join code"

GLOBAL = {
    "healthz": G_PUBLIC,
    "metrics": G_DJANGO_ADMIN,
    "core:home": G_PUBLIC,
    "core:ical_feed": G_PUBLIC,  # the export token in the URL is the credential
    "core:mail_click": G_PUBLIC,  # tracking link, token in the URL
    "core:mail_open": G_PUBLIC,  # tracking pixel, token in the URL
    "core:notify_manage": G_PUBLIC,  # notification manage link, token in the URL
    "core:notify_confirm": G_PUBLIC,  # follow confirmation page, token in the URL
    "core:notify_follow": G_PUBLIC,  # stop-following page, token in the URL
    "core:shortlink_redirect": G_PUBLIC,
    "referee_app_link": G_PUBLIC,  # app-store fallback page
    "android_assetlinks": G_PUBLIC,
    "apple_app_site_association": G_PUBLIC,
    "accounts:login": G_PUBLIC,
    "accounts:login_sent": G_PUBLIC,
    "accounts:verify": G_PUBLIC,
    "accounts:logout": G_LOGOUT,
    "core:sport_order": G_SIGNED_IN,  # the user's own sidebar order, any tournament
    "core:whats_new": G_SIGNED_IN,  # the changelog; any signed-in reader
    "core:organizer_request_create": G_SIGNED_IN,  # region admins are sent on to the create form
    "core:organizer_request_list": G_SIGNED_IN,  # your own requests, plus those you may decide
    "core:organizer_request_review": G_REQUEST_DECIDER,
    "core:join": G_PUBLIC,  # the code entry form
    "core:join_code": G_JOIN_CODE,
    # Region admins get the form; any other account is redirected to the organizer request form.
    "core:tournament_create": G_SIGNED_IN,
    "core:catigoal_import": G_REGION_ADMIN,
    "core:catigoal_import_confirm": G_REGION_ADMIN,
    "core:shortlink_list": G_SITE_ADMIN,
    "core:shortlink_create": G_SITE_ADMIN,
    "core:shortlink_edit": G_SITE_ADMIN,
    "core:shortlink_delete": G_SITE_ADMIN,
    "core:shortlink_qr": G_SITE_ADMIN,
    "documents:types": G_SITE_ADMIN,  # the site template library
    "documents:types_export": G_SITE_ADMIN,
    "documents:type_edit": G_SITE_ADMIN,
    "inspection:library": G_SITE_ADMIN,  # the site checklist library
    "interviews:library": G_SITE_ADMIN,  # the site interview template library
    "rescue_rules:library": G_SITE_ADMIN,  # the site Rescue rule set library
    "rescue_rules:library_edit": G_SITE_ADMIN,
    "rescue_rules:library_copy": G_SITE_ADMIN,
    "rescue_judge_templates:library": G_SITE_ADMIN,  # the site judge screen template library
    "rescue_judge_templates:library_edit": G_SITE_ADMIN,
    "rescue_judge_templates:library_edit_data": G_SITE_ADMIN,
    "rescue_judge_templates:library_copy": G_SITE_ADMIN,
    "rescue_tiles:library": G_SITE_ADMIN,  # the site Line tile library
    "rescue_tiles:library_edit": G_SITE_ADMIN,
    "rescue_tiles:library_copy": G_SITE_ADMIN,
    "rescue_tiles:library_new": G_SITE_ADMIN,
    "rescue_tiles:library_preview": G_SITE_ADMIN,
    "rescue_tiles:library_pdf": G_SITE_ADMIN,
    "rescue_elements:library": G_SITE_ADMIN,  # the site element type library
    "rescue_elements:library_new": G_SITE_ADMIN,
    "rescue_elements:library_edit": G_SITE_ADMIN,
    "rescue_elements:library_copy": G_SITE_ADMIN,
    # The public map builders: anyone; the POSTs only answer for the map they are given, nothing is stored.
    "rescue_public:home": G_PUBLIC,
    "rescue_public:line": G_PUBLIC,
    "rescue_public:maze": G_PUBLIC,
    "rescue_public:cards": G_PUBLIC,
    "rescue_public:check": G_PUBLIC,
    "rescue_public:png": G_PUBLIC,
    "rescue_public:targets_pdf": G_PUBLIC,
    "documents:scoring_library": G_SITE_ADMIN,  # the site scoring graph library
    "documents:scoring_library_edit": G_SITE_ADMIN,
    "documents:scoring_library_copy": G_SITE_ADMIN,
    "interviews:library_new": G_SITE_ADMIN,
    "interviews:library_edit": G_SITE_ADMIN,
    "interviews:library_delete": G_SITE_ADMIN,
    "inspection:library_edit": G_SITE_ADMIN,
    "inspection:library_copy": G_SITE_ADMIN,
    "inspection:library_delete": G_SITE_ADMIN,
    "documents:type_copy": G_SITE_ADMIN,
    "interviews:library_copy": G_SITE_ADMIN,
    "soccer_api:match_detail": G_API_TOKEN,
    "soccer_api:match_result": G_API_TOKEN,
    "soccer_api:match_conditions": G_API_TOKEN,
}


def _global_kind(route: Route) -> str | None:
    if route.pattern.startswith("admin/"):
        return G_DJANGO_ADMIN
    if route.pattern.startswith("^media/"):
        return G_DEBUG_MEDIA
    if route.pattern == "favicon.ico":  # unnamed: a redirect to the static icon
        return G_PUBLIC
    return GLOBAL.get(route.name)
