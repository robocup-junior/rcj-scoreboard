"""The access matrix: every URL pattern x method x caller x tournament visibility (#347).

The URL resolver is walked, so a new route cannot ship without a decision:

* a ``CapabilityRequiredMixin`` view is expected to admit exactly the callers that hold its
  reviewed ``CAPABILITIES`` policy (league sport, fixed sport, or tournament-wide),
  worked out here from ``core/roles.py``; the actual view declaration must match the policy;
* a ``PublicOrMemberMixin`` view must be listed in ``PUBLIC`` (the public keep-list) or
  ``MEMBERS`` (linked people only), so making a page public is a visible, reviewed change;
* object-dependent views (assigned referee, reviewer rows, ...) are in ``EXCEPTIONS`` with their
  own rule, team-link and key views in ``TOKEN``, root-mounted routes in ``GLOBAL``;
* any other route fails ``test_every_route_is_classified``, naming the route.

POSTs send an empty body, and every request runs in a rolled-back savepoint, so a permitted delete
leaves the world intact for the next request. Only allow-vs-deny is checked: allowed means "not a
403, a 404 or a bounce to the login page"; a denial is the exact status the caller should see
(a hidden tournament or a closed page answers a signed-in caller with 404, a visitor with the
login page, the same for a missing slug, #570).
"""

from __future__ import annotations

import datetime
import enum
import re
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import quote, urlsplit

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.signals import request_finished
from django.db import close_old_connections, transaction
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from PIL import Image

from core.contact_kinds import add_kind
from core.event_categories import add_category
from core.field_types import add_type as add_field_type
from core.ical.links import get_or_create_link
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import JoinLink, League, Mailing, TeamEvent
from core.roles import REVIEWER_ROLES, ROLES, Cap, Sport
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    MailTemplateFactory,
    OutboundEmailFactory,
    PersonFactory,
    RoleFactory,
    ShortLinkFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    VolunteerEventFactory,
    make_applicant,
)
from documents.models import SubmissionImage
from documents.tests.factories import (
    CabinetFileFactory,
    DocumentFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    SubmissionFileFactory,
    seed_item,
    tournament_type,
)
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
)
from interviews.tests.factories import InterviewFactory, InterviewTemplateFactory
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from soccer.models import RefereePlanDraft
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    ModuleFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

SOCCER, RESCUE, ONSTAGE = Sport.SOCCER.value, Sport.RESCUE.value, Sport.ONSTAGE.value


class Outcome(enum.Enum):
    ALLOW = "allowed (not 403 / 404 / login redirect)"
    FORBIDDEN = "403"
    NOT_FOUND = "404"
    LOGIN = "redirect to the login page"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    name: str  # "namespace:name", "" when the pattern has none
    pattern: str  # as written, joined across includes: "t/<slug:slug>/edit/"
    view: type | None  # None for function views
    callback: Callable

    @property
    def label(self) -> str:
        return f"{self.name or '(unnamed)'} /{self.pattern}"

    @property
    def kwarg_names(self) -> tuple[str, ...]:
        return tuple(re.findall(r"<(?:\w+:)?(\w+)>", self.pattern))

    @property
    def tournament_scoped(self) -> bool:
        return self.pattern.startswith("t/<slug:slug>/")

    @property
    def sports(self) -> tuple[str | None, ...]:
        """The leagues to exercise it against: a sport's own views get that sport's league,
        shared league views both, everything else runs once (``None``)."""
        if self.name in SOCCER_ONLY:
            return (SOCCER,)
        if self.name in TEAM_PHOTO_ROUTES or self.name in TEAM_PAGE_ROUTES:
            return (SOCCER,)  # the world's rescue league has no inspection setup
        if self.name in BLOCK_OWNER_ROUTES or self.name == "cabinet:team":
            return (SOCCER, RESCUE)  # a team's folder, in either sport
        if self.name in PORTAL_RESCUE_ONLY:
            return (RESCUE,)  # the world's one Cabinet file is a rescue team's
        if self.name in PORTAL:
            return (SOCCER, RESCUE)  # a team's own pages, in either sport
        if self.name == "cabinet:file":
            return (RESCUE,)  # the world's one cabinet file is a rescue team's
        module = self.view.__module__ if self.view else ""
        if module.startswith("soccer."):
            return (SOCCER,)
        if module.startswith("rescue."):
            return (RESCUE,)
        return (SOCCER, RESCUE) if "abbrev" in self.kwarg_names else (None,)


def _walk(patterns, prefix="", namespace=""):
    for entry in patterns:
        if isinstance(entry, URLResolver):
            ns = (
                f"{namespace}:{entry.namespace}"
                if namespace and entry.namespace
                else (entry.namespace or namespace)
            )
            yield from _walk(entry.url_patterns, prefix + str(entry.pattern), ns)
        elif isinstance(entry, URLPattern):
            name = f"{namespace}:{entry.name}" if namespace and entry.name else entry.name or ""
            yield Route(
                name=name,
                pattern=prefix + str(entry.pattern),
                view=getattr(entry.callback, "view_class", None),
                callback=entry.callback,
            )


ROUTES = list(_walk(get_resolver().url_patterns))
TOURNAMENT_ROUTES = [r for r in ROUTES if r.tournament_scoped]
GLOBAL_ROUTES = [r for r in ROUTES if not r.tournament_scoped]


# ---------------------------------------------------------------------------
# The declarations
# ---------------------------------------------------------------------------

# Shared-looking league views that only work on soccer leagues (a rescue league 404s for a host
# too, and has its own ``rescue:stage_create``); the matrix does not point them at rescue.
SOCCER_ONLY = frozenset(
    {
        "tournament:stage_create",
        "tournament:stage_apply_suggestion",
        "tournament:stage_edit",
        "tournament:stage_delete",
        "tournament:stage_create_next",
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
    "tournament:team_event_delete": CapabilityRule(Cap.SCHEDULE_EDIT, None),
    "tournament:delete": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    "tournament:archive": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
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
    "tournament:stage_create": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_apply_suggestion": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_reorder": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_edit": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:stage_create_next": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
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
    "tournament:team_import": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_confirm": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_template": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:team_import_example": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "tournament:field_types": CapabilityRule(Cap.TOURNAMENT_FIELDS_MANAGE, None),
    "tournament:field_type_delete": CapabilityRule(Cap.TOURNAMENT_FIELDS_MANAGE, None),
    "tournament:stage_series": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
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
    "tournament:referee_create": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "soccer:referee_plan": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "soccer:referee_plan_preview": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "soccer:referee_plan_apply": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_plan_settings": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import_template": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_import_confirm": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_edit": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_past_events": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_delete": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:calendar_referees": CapabilityRule(Cap.SCHEDULE_VIEW, None),
    "tournament:calendar_referees_paint": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_conflict_create": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_conflict_delete": CapabilityRule(Cap.REFEREES_MANAGE, SOCCER),
    "tournament:referee_conflict_reason": CapabilityRule(
        Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS, SOCCER
    ),
    "tournament:applications": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_approved": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:applications_declined": CapabilityRule(Cap.STAFF_GRANT, None),
    "tournament:join_links": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
    # Everyone: a sport's committee sees and adds its own sport's people; adding and removing
    # organizers is the POST.
    "tournament:people": CapabilityRule(
        Cap.VOLUNTEERS_MANAGE, None, post=Cap.TOURNAMENT_HOSTS_MANAGE
    ),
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
            "person_edit",
            "person_delete",
            "people_import",
            "people_import_confirm",
            "people_import_template",
            "roles",
            "role_create",
            "role_edit",
            "role_delete",
            "past_event_create",
            "past_event_edit",
            "past_event_delete",
            "applications_settings",
        )
    },
    "soccer:results_entry": CapabilityRule(Cap.RESULTS_ENTER, SOCCER),
    "soccer:match_result_json": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "soccer:match_entry_row": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "soccer:match_reopen": CapabilityRule(Cap.RESULTS_CORRECT, "league"),
    "soccer:match_reopen_confirm": CapabilityRule(Cap.RESULTS_CORRECT, "league"),
    "soccer:dashboard_jump_to_match": CapabilityRule(Cap.RESULTS_ENTER, SOCCER),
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
    "rescue:rounds": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:round_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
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
    "rescue:ranking_runs": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:ranking_documents": CapabilityRule(Cap.LEAGUE_CONFIGURE, RESCUE),
    "rescue:stage_create": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_maps": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_editor": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_delete": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_export": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_map_import": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_schedule": CapabilityRule(Cap.SCHEDULE_VIEW, "league", post=Cap.SCHEDULE_EDIT),
    "rescue:stage_runs": CapabilityRule(Cap.SCHEDULE_VIEW, "league", post=Cap.SCHEDULE_EDIT),
    "rescue:stage_run": CapabilityRule(Cap.SCHEDULE_VIEW, "league", post=Cap.SCHEDULE_EDIT),
    "rescue:stage_ranking": CapabilityRule(Cap.RANKING_VIEW, "league"),
    "rescue:stage_ranking_print": CapabilityRule(Cap.RANKING_VIEW, "league"),
    "rescue:stage_run_edit": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_technical_challenge": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_map_save_as": CapabilityRule(Cap.TOURNAMENT_MAPS_COPY, "league"),
    "rescue:stage_maps_pdf": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_run_judge_line": CapabilityRule(Cap.RESULTS_ENTER, "league"),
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
        "tournament:team_schedule",
        "tournament:team_follow",
        "soccer:next_matches",
        "soccer:league_next_matches",
        "soccer:schedule",
        "soccer:league_standings",
        "rescue:landing",
        "onstage:landing",
        "soccer:landing",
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
        "tournament:referee_list",
        "tournament:referee_detail",
        "tournament:referee_matches",
        "rescue:league",
        "rescue:stage",
        "soccer:stage_standings",
    }
)

# PublicOrMemberMixin pages whose POST is gated inline on a capability in the page's league
# (they do not use ``required_caps``). Anyone lacking it, a visitor included, gets a 403 (or the
# 404 of a closed page). A value may be
# ``(cap, sport)`` when the cap is read in one sport.
PUBLIC_POST = {
    # The referee page is the edit form for whoever holds referees.manage (DET-1).
    "tournament:referee_detail": (Cap.REFEREES_MANAGE, SOCCER),
}

# Views that, once the gate lets a caller in, look up an object named in the POST body and 404
# when an empty POST names none. For them "allowed" is a 404 on POST; a denied caller still sees
# the gate's own 403 / login redirect, so the two stay apart.
EMPTY_POST_404 = frozenset(
    {
        "soccer:robot_module_attach",  # module_pk
        "inspection:team",  # robot
        "inspection:robot_clear",  # robot
        "inspection:robot_rename",  # robot
        "documents:teams",  # team_pk
        "documents:review_reopen",  # reviewer
        "documents:review_clear_conflict",  # reviewer
        "documents:reviewers",  # action
        "documents:hub",  # action
        "rescue:stage_schedule",  # action
        "soccer:ranking_overall",  # action
        "soccer:ranking_matches",  # action
        "soccer:ranking_documents",  # action
        "rescue:ranking_overall",  # action
        "rescue:ranking_runs",  # action
        "rescue:ranking_documents",  # action
        "soccer:ranking_interviews",  # action
        "rescue:ranking_interviews",  # action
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
# ``CapabilityRule`` cannot say: they are pinned by an EXCEPTIONS rule instead.
ANY_OF_CAPS = frozenset({"inspection:hub"})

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
# open, changing one does not.
OBJECT_SPORT_403_ON_POST: dict[str, tuple[Cap, str | None]] = {
    "inspection:checklist_edit": (Cap.LEAGUE_CONFIGURE, None),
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
        "portal:schedule",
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
EXCEPTIONS: dict[str, Rule] = {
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
    "tournament:my_matches": Rule(
        lambda c, w: c.referee_linked,
        "the caller is a referee of this tournament (404 for everyone else, organizers too)",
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
    "tournament:application_decide": Rule(
        lambda c, w: (
            (
                w.tournament.volunteers_may_decide_requests
                and any(ROLES[key].sport == SOCCER for key in c.roles)
            )
            or Cap.TOURNAMENT_SETTINGS in c.caps(SOCCER)
            or Cap.VOLUNTEERS_MANAGE in c.caps(SOCCER)
        ),
        "organizers, the soccer committee (the world's request offers to referee, so it is a "
        "soccer application) or a volunteer holding a soccer role (Ruling AW); other volunteers "
        "are tested in test_applications.py",
    ),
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
        "the tournament is public and not archived, or the caller already is its referee "
        '(else a 404 "closed" page for all signed in)',
        denied=Outcome.NOT_FOUND,
    ),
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
    "documents:types": G_SITE_ADMIN,  # the site template library
    "documents:types_export": G_SITE_ADMIN,
    "documents:type_edit": G_SITE_ADMIN,
    "inspection:library": G_SITE_ADMIN,  # the site checklist library
    "interviews:library": G_SITE_ADMIN,  # the site interview template library
    "interviews:library_new": G_SITE_ADMIN,
    "interviews:library_edit": G_SITE_ADMIN,
    "interviews:library_delete": G_SITE_ADMIN,
    "inspection:library_edit": G_SITE_ADMIN,
    "soccer_api:match_detail": G_API_TOKEN,
    "soccer_api:match_result": G_API_TOKEN,
    "soccer_api:match_conditions": G_API_TOKEN,
}


def _global_kind(route: Route) -> str | None:
    if route.pattern.startswith("admin/"):
        return G_DJANGO_ADMIN
    if route.pattern.startswith("^media/"):
        return G_DEBUG_MEDIA
    return GLOBAL.get(route.name)


# ---------------------------------------------------------------------------
# Callers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Caller:
    """What a principal is, written out from the registry rather than read off the code under test."""

    kind: str  # ``tests.helpers.make_caller`` kind
    anonymous: bool = False  # logged out, or an account Django treats as logged out
    everything: bool = False  # host, region admin of the tournament, site admin
    roles: tuple[str, ...] = ()
    reviewer_rows: bool = False
    soccer_reviewer_rows: bool = False
    referee_linked: bool = False
    assigned_referee: bool = False
    site_admin: bool = False
    any_region_admin: bool = False

    @property
    def linked(self) -> bool:
        """Linked to the tournament: a seat, a reviewer row or a referee record (or host / admin
        rights over it); admin rights elsewhere are no link. Everyone else is the public."""
        linked = self.everything or self.roles or self.reviewer_rows or self.soccer_reviewer_rows
        return not self.anonymous and bool(linked or self.referee_linked)

    def in_sport(self, sport: str | None) -> bool:
        """Rights in a league of ``sport``: admin or host, a role or reviewer row of that sport,
        or a link that is no seat (a referee record). Another sport's staff are the public there."""
        if self.everything or self.referee_linked:
            return True
        if any(ROLES[k].sport == sport for k in self.roles):
            return True
        return self.soccer_reviewer_rows if sport == SOCCER else self.reviewer_rows

    def sees(self, public: bool) -> bool:
        """Whether the tournament shows: public, or the caller is linked to it."""
        return public or self.linked

    def caps(self, sport: str | None) -> frozenset[Cap]:
        """Capabilities in a league of ``sport`` (``None``: anywhere in the tournament)."""
        if self.everything:
            return frozenset(Cap)
        held: set[Cap] = set()
        for key in self.roles:
            if sport in (None, ROLES[key].sport):
                held |= ROLES[key].caps
        if self.reviewer_rows and sport in (None, RESCUE):
            held |= ROLES[REVIEWER_ROLES[Sport.RESCUE]].caps
        return frozenset(held)


CALLERS = {
    c.kind: c
    for c in [
        Caller("anon", anonymous=True),
        Caller("inactive_host", anonymous=True),
        Caller("inactive_superuser", anonymous=True),
        Caller("viewer"),
        Caller("foreign_admin", any_region_admin=True),
        # The results desk: judge + committee (no referee role).
        Caller("scorer", roles=("rescue.judge", "soccer.committee")),
        *(
            Caller(
                key,
                roles=(key,),
                reviewer_rows=key == REVIEWER_ROLES[Sport.RESCUE],  # a grant mirrors its rows
                soccer_reviewer_rows=key == "soccer.reviewer",
            )
            for key in ROLES
        ),
        Caller("reviewer_row", reviewer_rows=True),
        Caller("referee", referee_linked=True),
        Caller("assigned_referee", referee_linked=True, assigned_referee=True),
        Caller("host", everything=True),
        Caller("region_admin", everything=True, any_region_admin=True),
        Caller("superuser", everything=True, site_admin=True, any_region_admin=True),
    ]
}


# ---------------------------------------------------------------------------
# The world: one of everything a route can point at
# ---------------------------------------------------------------------------

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92"
    b"\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


@dataclass
class World:
    tournament: object
    league: dict  # sport -> League
    stage: dict  # "soccer" | "line" | "maze" | "simulation" | "technical_challenge" -> Stage
    entry: dict  # sport -> StageEntry
    team: dict  # sport -> Team
    run: dict  # rescue stage kind -> RescueRun
    map: dict  # rescue stage kind -> RescueMap
    match: object
    match_referee: object
    referee: object
    referee_availability: object
    referee_conflict: object
    referee_plan_draft: object
    field: object
    field_availability: object
    rescue_field_availability: object
    robot: object
    module: object
    photo: object
    email: object
    draft: object
    template: object
    rescue_field: object
    room: object
    rescue_round: object
    shortlink: object
    volunteer: object
    volunteer_role: object
    volunteer_event: object
    volunteer_request: object
    export_link: dict  # sport -> an active calendar link of that sport's league
    team_event: dict  # sport -> a team event for that sport's league
    inspection_checklist: object
    rescue_checklist: object  # the same, a rescue one
    site_checklist: object  # a template of the site checklist library
    event_category: object  # a custom (deletable) event category
    field_type: object  # a custom (deletable) field type
    contact_kind: object  # a custom (deletable) contact kind
    item: dict  # sport -> a document of that sport's league (soccer's has a choice question)
    doc_type: object  # a tournament copy of a site template (for soccer)
    site_type: object  # a template of the site library
    answer_image: object
    review_file: dict  # sport -> an uploaded file of that sport's team for the sport's document
    cabinet_file: object  # a rescue team's Cabinet folder file
    interview: dict  # sport -> the interview of that sport's league
    interview_template: object  # a tournament template for soccer
    site_interview_template: object  # a template of the site interview library


def _team_event(tournament, league, team):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        starts_at=datetime.datetime.combine(
            tournament.start_date, datetime.time(9), tzinfo=datetime.UTC
        ),
        ends_at=datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 15), tzinfo=datetime.UTC
        ),
    )
    event.leagues.add(league)
    event.teams.add(team)
    return event


def build_world(public: bool) -> World:
    tournament = TournamentFactory(is_public=public)
    JoinLink.create_for(tournament)  # for the root-mounted /join/<code>/ route
    so = LeagueFactory(tournament=tournament, abbrev="SO", league_type=League.Type.SOCCER)
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)

    soccer_stage, (so_entry, _other) = make_soccer_stage(entries=2, league=so)
    so_team = so_entry.team
    match = MatchFactory(
        stage=soccer_stage,
        scheduled_start=datetime.datetime.combine(
            tournament.start_date, datetime.time(10), tzinfo=datetime.UTC
        ),
    )
    referee = RefereeFactory(tournament=tournament)
    robot = RobotFactory(team=so_team, number=1)
    field = FieldFactory(tournament=tournament)
    so.fields.add(field)
    LeagueInspectionFactory(league=so)
    rescue_field = RescueFieldFactory(tournament=tournament)
    rl.fields.add(rescue_field)

    def rescue_stage(stage_type):
        return StageFactory(league=rl, league_app=RESCUE_APP_LABEL, stage_type=stage_type)

    line = rescue_stage(RESCUE_STAGE_TYPE_LINE)
    maze = rescue_stage(RESCUE_STAGE_TYPE_MAZE)
    simulation = rescue_stage(RESCUE_STAGE_TYPE_SIMULATION)
    challenge = rescue_stage(RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE)
    line_map = RescueMapFactory(stage=line, is_finished=True)
    maze_map = RescueMazeMapFactory(stage=maze, is_finished=True)
    rl_team = TeamFactory(league=rl)
    item = {SOCCER: seed_item(so, "community_award")[0], RESCUE: DocumentFactory(league=rl)}
    doc_type = tournament_type(tournament, "poster")
    for document in item.values():  # a rubric section reviewers can be assigned to
        ReviewQuestionFactory(review_block=ReviewBlockFactory(document=document))
    review_file = {
        sport: SubmissionFileFactory(
            submission=SubmissionFactory(
                team=team, document=item[sport], submitted_at=datetime.datetime.now(datetime.UTC)
            ),
            question_id="q",
        )
        for sport, team in ((SOCCER, so_team), (RESCUE, rl_team))
    }
    for stored in review_file.values():
        stored.submission.record_version()  # the submitted version holds the file reviewers get

    return World(
        tournament=tournament,
        league={SOCCER: so, RESCUE: rl},
        stage={
            SOCCER: soccer_stage,
            RESCUE_STAGE_TYPE_LINE: line,
            RESCUE_STAGE_TYPE_MAZE: maze,
            RESCUE_STAGE_TYPE_SIMULATION: simulation,
            RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE: challenge,
        },
        entry={SOCCER: so_entry, RESCUE: StageEntryFactory(stage=line, team=rl_team)},
        team={SOCCER: so_team, RESCUE: rl_team},
        run={
            RESCUE_STAGE_TYPE_LINE: RescueRunFactory(stage=line, map=line_map),
            RESCUE_STAGE_TYPE_MAZE: RescueRunFactory(stage=maze, map=maze_map),
            RESCUE_STAGE_TYPE_SIMULATION: RescueRunFactory(stage=simulation),
        },
        map={RESCUE_STAGE_TYPE_LINE: line_map, RESCUE_STAGE_TYPE_MAZE: maze_map},
        match=match,
        match_referee=MatchRefereeFactory(match=match, referee=referee),
        referee=referee,
        referee_availability=RefereeAvailabilityFactory(referee=referee),
        # A team with no match against ``referee``'s assignment, so its row can be removed.
        referee_plan_draft=RefereePlanDraft.objects.create(tournament=tournament),
        referee_conflict=RefereeTeamConflictFactory(
            referee=referee, team=TeamFactory(league=so), reason="Sibling plays here"
        ),
        field=field,
        field_availability=FieldAvailabilityFactory(field=field),
        rescue_field_availability=FieldAvailabilityFactory(field=rescue_field),
        robot=robot,
        module=ModuleFactory(tournament=tournament, robot=robot),
        photo=PhotoFactory(robot=robot),
        email=OutboundEmailFactory(tournament=tournament, team=so_team),
        draft=Mailing.objects.create(tournament=tournament, subject="Draft", status="draft"),
        template=MailTemplateFactory(tournament=tournament),
        rescue_field=rescue_field,
        room=FieldFactory(tournament=tournament, group="room", name="Room 1", short_name="R1"),
        rescue_round=RescueRoundFactory(tournament=tournament),
        shortlink=ShortLinkFactory(),
        volunteer=PersonFactory(tournament=tournament),
        volunteer_role=RoleFactory(tournament=tournament),
        volunteer_event=VolunteerEventFactory(tournament=tournament),
        volunteer_request=make_applicant(tournament=tournament),
        export_link={
            SOCCER: get_or_create_link(tournament, "league", league=so)[0],
            RESCUE: get_or_create_link(tournament, "league", league=rl)[0],
        },
        team_event={
            SOCCER: _team_event(tournament, so, so_team),
            RESCUE: _team_event(tournament, rl, rl_team),
        },
        inspection_checklist=ChecklistTemplateFactory(tournament=tournament),
        # The hub lists a sport's checklists under that sport: each committee reaches one, and
        # the rescue one is in use so that its row links the "switch leagues and delete" page.
        rescue_checklist=InspectionPointFactory(
            league=rl, checklist=ChecklistTemplateFactory(tournament=tournament, sport=RESCUE)
        ).checklist,
        event_category=add_category(tournament, "Jury walk"),
        field_type=add_field_type(tournament, "Jury arena"),
        contact_kind=add_kind(tournament, "Coach"),
        item=item,
        doc_type=doc_type,
        site_type=doc_type.source,
        site_checklist=ChecklistTemplateFactory(tournament=None),
        review_file=review_file,
        cabinet_file=CabinetFileFactory(tournament=tournament, team=rl_team),
        interview={SOCCER: InterviewFactory(league=so), RESCUE: InterviewFactory(league=rl)},
        interview_template=InterviewTemplateFactory(tournament=tournament, audience=SOCCER),
        site_interview_template=InterviewTemplateFactory(tournament=None),
        answer_image=SubmissionImage.objects.create(
            submission=review_file[RESCUE].submission,
            question_id="q",
            file=ContentFile(_PNG, name="answer.png"),
        ),
    )


# What a ``pk`` kwarg means, by where it sits in the pattern (first match wins).
_PK_KINDS = [
    ("/documents/types/<int:pk>/", "doc_type"),
    ("/documents/<int:pk>/", "item"),
    ("/interviews/templates/<int:pk>/", "interview_template"),
    ("/interviews/<int:pk>/", "interview"),
    ("/inspection/checklists/<int:pk>/", "inspection_checklist"),
    ("/calendar/links/<int:pk>/", "export_link"),
    ("/team-events/<int:pk>/", "team_event"),
    ("/people/applications/<int:pk>/", "volunteer_request"),
    ("/referees/join-links/<int:pk>/", "join_link"),
    ("/people/join-links/<int:pk>/", "join_link"),
    ("/event-categories/<int:pk>/", "event_category"),
    ("/field-types/<int:pk>/", "field_type"),
    ("/contact-kinds/<int:pk>/", "contact_kind"),
    ("/people/roles/<int:pk>/", "volunteer_role"),
    ("/people/past-tournaments/<int:pk>/", "volunteer_event"),
    ("/people/<int:pk>/", "volunteer"),
    ("/stages/<int:pk>/", "stage"),
    ("/teams/<int:pk>/", "team"),
    ("/fields/locations/<int:pk>/", "field"),
    ("/fields/<int:pk>/", "field"),
    ("/referees/<int:pk>/", "referee"),
    ("/rounds/<int:pk>/", "rescue_round"),
    ("/mail/sent/<int:pk>/", "email"),
    ("/mail/drafts/<int:pk>/", "draft"),
    ("/mail/templates/<int:pk>/", "template"),
    ("/modules/<int:pk>/", "module"),
]
# Rescue views that only accept one kind of stage; every other stage is the sport's first one.
_STAGE_KIND = {
    "rescue:stage_run_judge_line": RESCUE_STAGE_TYPE_LINE,
    "rescue:stage_run_judge_maze": RESCUE_STAGE_TYPE_MAZE,
    "rescue:stage_run_judge_simulation": RESCUE_STAGE_TYPE_SIMULATION,
    "rescue:stage_technical_challenge": RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
}


def route_kwargs(route: Route, world: World, sport: str | None) -> dict:
    """The URL kwargs that reach every object the route names, in a league of ``sport``."""
    sport = sport or SOCCER
    path = f"/{route.pattern}"
    stage_kind = _STAGE_KIND.get(route.name, SOCCER if sport == SOCCER else RESCUE_STAGE_TYPE_LINE)

    def pk_of(kind):
        return {
            "stage": world.stage[stage_kind],
            "team": world.team[sport],
            "field": world.rescue_field if sport == RESCUE else world.field,
            "referee": world.referee,
            "rescue_round": world.rescue_round,
            "email": world.email,
            "draft": world.draft,
            "template": world.template,
            "module": world.module,
            "volunteer": world.volunteer,
            "volunteer_role": world.volunteer_role,
            "volunteer_event": world.volunteer_event,
            "volunteer_request": world.volunteer_request,
            "join_link": world.tournament.join_links.get(),
            "export_link": world.export_link[sport],
            "team_event": world.team_event[sport],
            "event_category": world.event_category,
            "field_type": world.field_type,
            "inspection_checklist": (
                world.rescue_checklist if sport == RESCUE else world.inspection_checklist
            ),
            "contact_kind": world.contact_kind,
            "item": world.item[sport],
            "doc_type": world.doc_type,
            "interview": world.interview[sport],
            "interview_template": world.interview_template,
        }[kind].pk

    values = {
        "kind": "blank",
        "slug": world.tournament.slug,
        "sport": sport,
        "abbrev": world.league[sport].abbrev,
        "eid": world.entry[sport].pk,
        "aid": (
            world.rescue_field_availability if sport == RESCUE else world.field_availability
        ).pk,
        "code": world.match.code,
        "ref": str(world.match.number),
        "rest": "edit/",
        "mr_pk": world.match_referee.pk,
        "cid": world.referee_conflict.pk,
        "draft_pk": world.referee_plan_draft.pk,
        "run_pk": world.run[stage_kind].pk if stage_kind in world.run else None,
        "map_pk": world.map.get(stage_kind, world.map[RESCUE_STAGE_TYPE_LINE]).pk,
        "number": world.match.number if "/matches/" in path else world.robot.number,
        "module_pk": world.module.pk,
        "photo_pk": world.photo.pk,
        "key": world.answer_image.access_key,
    }
    kwargs = {}
    for name in route.kwarg_names:
        if name == "pk":
            kind = next((k for part, k in _PK_KINDS if part in path), None)
            assert kind, f"{route.label}: no rule says what `pk` is here; add one to _PK_KINDS"
            kwargs[name] = pk_of(kind)
        elif name == "team_pk":
            kwargs[name] = world.team[sport].pk
        elif name == "file_pk":
            kwargs[name] = world.cabinet_file.pk
        elif name == "question_id":
            kwargs[name] = world.review_file[sport].question_id
        elif name in values:
            kwargs[name] = values[name]
        else:
            raise AssertionError(f"{route.label}: no fixture for URL kwarg `{name}`")
    return kwargs


def url_for(route: Route, kwargs: dict) -> str:
    def fill(match):
        return quote(str(kwargs[match.group(1)]), safe="")  # match codes hold a "#"

    return "/" + re.sub(r"<(?:\w+:)?(\w+)>", fill, route.pattern)


# ---------------------------------------------------------------------------
# Expectations
# ---------------------------------------------------------------------------


def _declared_cap(view, method: str) -> Cap:
    caps = view.required_caps
    if not isinstance(caps, dict):
        return caps
    return caps.get(method) or caps["GET" if method == "GET" else "POST"]


def _declared_scope(view) -> str | None:
    """Describe the scope the implementation resolves, solely to compare it with the pin."""
    resolves_league = (
        issubclass(view, LeagueScopedMixin)
        or view.capability_league is not CapabilityRequiredMixin.capability_league
    )
    return "league" if resolves_league else view.capability_sport


def _scope_sport(route: Route, league_sport: str | None) -> str | None:
    scope = CAPABILITIES[route.name].scope
    return league_sport if scope == "league" else scope


def route_class(route: Route) -> str:
    """``token`` / ``exception`` / ``public`` / ``member`` / ``capability``, or raise naming it."""
    view = route.view
    assert view is not None, f"{route.label}: a function view; classify it in the matrix"
    if route.name in TOKEN:
        return "token"
    if route.name in PORTAL:
        return "portal"
    if route.name in EXCEPTIONS:
        return "exception"
    if route.name in PUBLIC:
        return "public"
    if route.name in MEMBERS:
        return "member"
    if route.name in CAPABILITIES:
        assert issubclass(view, CapabilityRequiredMixin), (
            f"{route.label}: pinned capability route lost CapabilityRequiredMixin"
        )
        policy = CAPABILITIES[route.name]
        assert view.required_caps is not None, f"{route.label}: missing required_caps"
        for method in ("GET", "POST"):
            declared = _declared_cap(view, method)
            assert declared == policy.cap(method), (
                f"{route.label}: {method} requires {declared!r}; "
                f"CAPABILITIES pins {policy.cap(method)!r}"
            )
        assert _declared_scope(view) == policy.scope, (
            f"{route.label}: capability scope {_declared_scope(view)!r}; "
            f"CAPABILITIES pins {policy.scope!r}"
        )
        return "capability"
    raise AssertionError(
        f"{route.label} ({view.__module__}.{view.__name__}) is not classified: give the view "
        "`required_caps` and pin it in CAPABILITIES, or list it in PUBLIC, EXCEPTIONS or TOKEN "
        "in core/tests/test_access_matrix.py"
    )


def expected_outcome(
    route: Route, caller: Caller, method: str, *, public: bool, sport: str | None, world: World
) -> Outcome:
    outcome = _gate_outcome(route, caller, method, public=public, sport=sport, world=world)
    if outcome is Outcome.ALLOW and method == "POST" and route.name in EMPTY_POST_404:
        return Outcome.NOT_FOUND
    rule = EXCEPTIONS.get(route.name)
    if (
        outcome is Outcome.ALLOW
        and rule
        and rule.assigned_only
        and hasattr(route.view, method.lower())
    ):
        return Outcome.FORBIDDEN
    if (
        outcome is Outcome.ALLOW
        and route.name in OBJECT_SPORT_404
        and (method == "GET" or route.name in OBJECT_SPORT_404_ON_POST)
        and hasattr(route.view, method.lower())  # else a 405 before the object is read
    ):
        cap, object_sport = OBJECT_SPORT_404[route.name]
        if cap not in caller.caps(object_sport):
            return Outcome.NOT_FOUND
    if outcome is Outcome.ALLOW and route.name in HOST_ONLY_403 and not caller.everything:
        return Outcome.FORBIDDEN
    if outcome is Outcome.ALLOW and route.name in OBJECT_SPORT_403_ON_POST and method == "POST":
        cap, object_sport = OBJECT_SPORT_403_ON_POST[route.name]
        if cap not in caller.caps(object_sport or sport or SOCCER):
            return Outcome.FORBIDDEN
    if outcome is Outcome.ALLOW and route.name in OBJECT_SPORT_403:
        cap, object_sport = OBJECT_SPORT_403[route.name]
        # The file downloads take no POST: the gate lets it through to a 405.
        file_post = route.name.endswith(("_file", ":file")) and method == "POST"
        if cap not in caller.caps(object_sport or sport or SOCCER) and not file_post:
            return Outcome.FORBIDDEN
    return outcome


def _gate_outcome(
    route: Route, caller: Caller, method: str, *, public: bool, sport: str | None, world: World
) -> Outcome:
    klass = route_class(route)
    if klass == "token":
        return Outcome.ALLOW
    if klass == "portal":
        if caller.anonymous:
            return Outcome.LOGIN
        if caller.everything or VIEW_AS_TEAM_CAPS & caller.caps(sport):
            return Outcome.ALLOW
        return Outcome.NOT_FOUND
    if not caller.sees(public):
        return Outcome.LOGIN if caller.anonymous else Outcome.NOT_FOUND
    if klass == "member" and not caller.linked:
        # closed to the public, on a public tournament too
        return Outcome.LOGIN if caller.anonymous else Outcome.NOT_FOUND
    if (
        klass == "member"
        and issubclass(route.view, LeagueScopedMixin)
        and not caller.in_sport(sport)
    ):
        # Another sport's staff are the public in this league (Cap.LEAGUE_CONFIGURE rule)
        return Outcome.NOT_FOUND
    if klass in ("public", "member"):
        inline = PUBLIC_POST.get(route.name) if method != "GET" else None
        if isinstance(inline, tuple):  # (cap, the sport it is read in)
            inline, sport = inline
        if inline and inline not in caller.caps(sport):
            return Outcome.FORBIDDEN
        return Outcome.ALLOW
    if caller.anonymous:
        return Outcome.LOGIN
    if klass == "exception":
        rule = EXCEPTIONS[route.name]
        if rule.get_only and method != "GET":
            return Outcome.ALLOW
        allows = rule.by_sport[sport or SOCCER] if rule.by_sport else rule.allows
        return Outcome.ALLOW if allows(caller, world) else rule.denied
    if CAPABILITIES[route.name].cap(method) not in caller.caps(_scope_sport(route, sport)):
        return Outcome.FORBIDDEN
    if (
        route.name in NEEDS_SCHEDULABLE_LEAGUE
        and not caller.everything
        and not any(Cap.SCHEDULE_EDIT in caller.caps(sp) for sp in (SOCCER, RESCUE))
    ):
        return Outcome.FORBIDDEN
    if (
        route.name in NEEDS_HUB_SPORT
        and not caller.everything
        and not any(CAPABILITIES[route.name].cap(method) in caller.caps(sp) for sp in HUB_SPORTS)
    ):
        return Outcome.FORBIDDEN
    return Outcome.ALLOW


def observed_outcome(response, *, login_path="/accounts/login/") -> Outcome:
    if response.status_code == 403:
        return Outcome.FORBIDDEN
    if response.status_code == 404:
        return Outcome.NOT_FOUND
    if response.status_code == 302 and urlsplit(response["Location"]).path == login_path:
        return Outcome.LOGIN
    return Outcome.ALLOW


def send(client: Client, method: str, url: str, data: dict | None = None):
    """One request in a savepoint that is rolled back, so a permitted POST deletes nothing."""
    with transaction.atomic():
        response = getattr(client, method)(url, data or {})
        if response.streaming:
            # As Django's test client does: closing fires request_finished, whose
            # close_old_connections would close the connection mid-transaction.
            request_finished.disconnect(close_old_connections)
            try:
                response.close()
            finally:
                request_finished.connect(close_old_connections)
        transaction.set_rollback(True)
    return response


def crash_note(client: Client, response) -> str | None:
    """Describe a 5xx answer (the client swallows the exception), else None."""
    if response.status_code < 500:
        return None
    exc = (getattr(client, "exc_info", None) or (None, None, None))[1]
    return (
        f"{response.status_code} {type(exc).__name__}: {exc}" if exc else str(response.status_code)
    )


def new_client(kind: str, world: World) -> Client:
    client = Client(raise_request_exception=False)
    if kind != "anon":
        client.force_login(make_caller(kind, world.tournament, match=world.match))
    return client


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_every_route_is_classified():
    """No route escapes the matrix, and the declarations agree with the views they describe."""
    problems = []
    for route in TOURNAMENT_ROUTES:
        try:
            klass = route_class(route)
        except AssertionError as exc:
            problems.append(str(exc))
            continue
        view = route.view
        is_public_view = issubclass(view, PublicOrMemberMixin)
        if is_public_view and klass not in ("public", "member", "token"):
            problems.append(f"{route.label}: PublicOrMemberMixin view missing from PUBLIC/MEMBERS")
        if klass in ("public", "member") and not is_public_view:
            problems.append(f"{route.label}: in {klass.upper()} but not a PublicOrMemberMixin view")
        if klass == "capability" and view.required_caps is None:
            problems.append(f"{route.label}: CapabilityRequiredMixin view without required_caps")
        if (
            klass in ("exception", "token", "portal")
            and issubclass(view, CapabilityRequiredMixin)
            and route.name not in ANY_OF_CAPS
        ):
            problems.append(f"{route.label}: plain capability view listed in {klass.upper()}")
    for route in GLOBAL_ROUTES:
        if _global_kind(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from GLOBAL")
    names = {r.name for r in TOURNAMENT_ROUTES}
    for table, label in (
        (PUBLIC, "PUBLIC"),
        (MEMBERS, "MEMBERS"),
        (TOKEN, "TOKEN"),
        (PORTAL, "PORTAL"),
        (set(EXCEPTIONS), "EXCEPTIONS"),
        (set(CAPABILITIES), "CAPABILITIES"),
    ):
        problems += [f"{label} names no route: {n}" for n in sorted(table - names)]
    problems += [
        f"GLOBAL names no route: {n}" for n in sorted(set(GLOBAL) - {r.name for r in GLOBAL_ROUTES})
    ]
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.parametrize(
    ("name", "required_caps"),
    [
        ("tournament:league_edit", Cap.SCHEDULE_VIEW),
        ("tournament:league_edit", None),
        ("rescue:stage_schedule", {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_VIEW}),
    ],
    ids=["wrong-capability", "missing-guard", "weakened-post-guard"],
)
def test_classifier_rejects_changed_capability_guard(name, required_caps, monkeypatch):
    route = next(route for route in TOURNAMENT_ROUTES if route.name == name)
    monkeypatch.setattr(route.view, "required_caps", required_caps)
    with pytest.raises(AssertionError, match=r"CAPABILITIES pins|missing required_caps"):
        route_class(route)


def test_classifier_rejects_changed_capability_scope(monkeypatch):
    route = next(route for route in TOURNAMENT_ROUTES if route.name == "soccer:results_entry")
    monkeypatch.setattr(route.view, "capability_sport", None)
    with pytest.raises(AssertionError, match=r"capability scope.*CAPABILITIES pins"):
        route_class(route)


def test_roles_cover_the_registry():
    """The matrix tries every staff role; a role added to core/roles.py must be added here."""
    assert {c for c in CALLERS if c in ROLES} == set(ROLES)


@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
@pytest.mark.parametrize("kind", list(CALLERS))
def test_tournament_routes_by_caller(kind, public, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(public)
    caller = CALLERS[kind]
    client = new_client(kind, world)

    mismatches = []
    for route in TOURNAMENT_ROUTES:
        for sport in route.sports:
            url = url_for(route, route_kwargs(route, world, sport))
            for method in ("get", "post"):
                want = expected_outcome(
                    route, caller, method.upper(), public=public, sport=sport, world=world
                )
                response = send(client, method, url)
                if note := crash_note(client, response):
                    mismatches.append(
                        f"SERVER ERROR {method.upper()} {route.label} [{sport or '-'}] {url} "
                        f"caller={kind} tournament={'public' if public else 'private'} "
                        f"(expected {want.name}): {note}"
                    )
                    continue
                got = observed_outcome(response)
                if want != got:
                    mismatches.append(
                        f"{method.upper()} {route.label} [{sport or '-'}] {url}: "
                        f"expected {want.name} ({want.value}), got {got.name}"
                    )
    assert not mismatches, f"{kind} on a {'public' if public else 'private'} tournament:\n" + (
        "\n".join(mismatches)
    )


# Swap only the league abbreviation: the original stage/team/run IDs must never be
# usable in the other league. League-only inspection and display pages are shared
# deliberately.
_WRONG_ABBREV_HANDLER_STATUS = {
    "soccer:league_next_matches": {"GET": 200},  # an empty public display
    # The full standings page takes no stage: another league's abbreviation shows that league.
    "soccer:league_standings": {"GET": 200},
    # robot_module_register is a soccer-only route: a rescue league's abbreviation is a 404.
}


def _wrong_abbrev_expected(route, caller, method, *, public, sport):
    """Exact gate denial, otherwise the independently reviewed handler response."""
    if not caller.sees(public):
        return Outcome.LOGIN if caller.anonymous else Outcome.NOT_FOUND
    if route.name in MEMBERS and not caller.linked:
        return Outcome.LOGIN if caller.anonymous else Outcome.NOT_FOUND
    if route.name in PUBLIC | MEMBERS:
        return _WRONG_ABBREV_HANDLER_STATUS.get(route.name, {}).get(method, 404)
    if caller.anonymous:
        return Outcome.LOGIN
    # Stage creation resolves a soccer-only league while checking the capability.
    if route.name in ("tournament:stage_create", "tournament:stage_apply_suggestion"):
        return Outcome.NOT_FOUND
    if route.name in EXCEPTIONS:
        assert route.name.startswith("documents:review_"), (
            f"{route.label}: no rule says how a wrong league reads"
        )
        if not caller.caps(sport) & {Cap.DOCS_CONFIGURE, Cap.DOCS_REVIEW}:
            return Outcome.FORBIDDEN
    else:
        policy = CAPABILITIES[route.name]
        if policy.cap(method) not in caller.caps(_scope_sport(route, sport)):
            return Outcome.FORBIDDEN
    return _WRONG_ABBREV_HANDLER_STATUS.get(route.name, {}).get(method, 404)


@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
@pytest.mark.parametrize("kind", list(CALLERS))
def test_sport_routes_with_another_leagues_abbreviation(kind, public, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(public)
    caller = CALLERS[kind]
    client = new_client(kind, world)
    mismatches = []
    for route in TOURNAMENT_ROUTES:
        if "abbrev" not in route.kwarg_names or len(route.sports) != 1:
            continue
        own_sport = route.sports[0]
        other_sport = RESCUE if own_sport == SOCCER else SOCCER
        kwargs = route_kwargs(route, world, own_sport)
        kwargs["abbrev"] = world.league[other_sport].abbrev
        for method in ("GET", "POST"):
            if not hasattr(route.view, method.lower()) or method.lower() not in getattr(
                route.view, "http_method_names", (method.lower(),)
            ):
                continue  # only exercise methods the view actually serves
            want = _wrong_abbrev_expected(route, caller, method, public=public, sport=other_sport)
            response = send(client, method.lower(), url_for(route, kwargs))
            got = observed_outcome(response)
            if not isinstance(want, Outcome) and got is not Outcome.LOGIN:
                got = response.status_code
            if got != want:
                mismatches.append(
                    f"{method} {route.label} [{own_sport} IDs in {other_sport}]: "
                    f"expected {want}, got {got}; {crash_note(client, response) or ''}"
                )
    assert not mismatches, f"{kind} on a {'public' if public else 'private'} tournament:\n" + (
        "\n".join(mismatches)
    )


@pytest.mark.parametrize(
    "name",
    ["soccer:robot_module_register", "soccer:robot_module_attach"],
)
def test_valid_inspection_posts_cannot_address_a_team_in_another_league(name, settings, tmp_path):
    from soccer.module_forms import ModuleForm

    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    # Give the destination a valid profile: rejection must be about the foreign team,
    # rather than about rescue inspection not being configured.
    LeagueInspectionFactory(league=world.league[RESCUE], category="rescue_line", robots_per_team=1)
    client = new_client("host", world)  # bypass all capabilities to reach the object boundary
    route = next(route for route in TOURNAMENT_ROUTES if route.name == name)
    kwargs = route_kwargs(route, world, SOCCER)
    kwargs["abbrev"] = world.league[RESCUE].abbrev
    if name == "soccer:robot_module_register":
        data = {"mac_address": "11:22:33:44:55:66"}
        assert ModuleForm(data, tournament=world.tournament).is_valid()
    else:
        unattached = ModuleFactory(tournament=world.tournament, robot=None)
        data = {"module_pk": unattached.pk}
    response = send(client, "post", url_for(route, kwargs), data)
    assert response.status_code == 404, crash_note(client, response)


def test_a_valid_photo_post_cannot_address_a_team_of_another_tournament(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    foreign = TeamFactory(league=LeagueFactory())
    client = new_client("host", world)  # bypass all capabilities to reach the object boundary
    route = next(route for route in TOURNAMENT_ROUTES if route.name == "inspection:photo_upload")
    kwargs = {**route_kwargs(route, world, SOCCER), "team_pk": foreign.pk}
    image = BytesIO()
    Image.new("RGB", (2, 2), "red").save(image, format="PNG")
    photo = SimpleUploadedFile("photo.png", image.getvalue(), content_type="image/png")
    response = send(client, "post", url_for(route, kwargs), {"image": photo})
    assert response.status_code == 404, crash_note(client, response)


@pytest.mark.parametrize("kind", list(CALLERS))
def test_soccer_standings_rejects_a_rescue_stage(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    client = new_client(kind, world)
    route = next(route for route in TOURNAMENT_ROUTES if route.name == "soccer:stage_standings")
    kwargs = route_kwargs(route, world, RESCUE)
    # A members-only page: a visitor is sent to sign in before the stage is looked up (#570).
    status = 302 if CALLERS[kind].anonymous else 404
    assert send(client, "get", url_for(route, kwargs)).status_code == status


# 405 as well: a view with no handler for the method answers before it looks anything up.
_NOTHING_THERE = (404, 405)


@pytest.mark.parametrize("kind", ["anon", "host", "superuser"])
def test_an_unknown_tournament_is_a_404_or_a_sign_in_everywhere(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    client = new_client(kind, world)
    wrong = []
    for route in TOURNAMENT_ROUTES:
        for sport in route.sports:
            kwargs = {**route_kwargs(route, world, sport), "slug": "no-such-tournament"}
            for method in ("get", "post"):
                response = send(client, method, url_for(route, kwargs))
                if kind == "anon" and route.name not in TOKEN:
                    # A stranger is sent to sign in before any lookup (#570), so a missing
                    # tournament is not told apart from an existing one.
                    if response.status_code != 302 or "/accounts/" not in response["Location"]:
                        wrong.append(
                            f"{method.upper()} {route.label}: {response.status_code} "
                            f"{response.get('Location', '')}"
                        )
                elif response.status_code not in _NOTHING_THERE:
                    wrong.append(f"{method.upper()} {route.label}: {response.status_code}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("kind", list(CALLERS))
def test_a_wrong_team_token_is_a_404_for_everyone(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    client = new_client(kind, world)
    wrong = []
    for route in TOURNAMENT_ROUTES:
        if route.name not in TOKEN:
            continue
        kwargs = route_kwargs(route, world, route.sports[0])
        for name in ("token", "key"):
            if name in kwargs:
                kwargs[name] = "not-a-real-credential"
        for method in ("get", "post"):
            response = send(client, method, url_for(route, kwargs))
            if response.status_code not in _NOTHING_THERE:
                wrong.append(f"{method.upper()} {route.label}: {response.status_code}")
    assert not wrong, "\n".join(wrong)


# --- root-mounted routes -----------------------------------------------------


def _global_kwargs(route: Route, world: World) -> dict:
    values = {
        "kind": "blank",
        "pk": {
            "documents:type_edit": world.site_type.pk,
            "inspection:library_edit": world.site_checklist.pk,
            "interviews:library_edit": world.site_interview_template.pk,
            "interviews:library_delete": world.site_interview_template.pk,
        }.get(route.name, world.shortlink.pk),
        "code": world.tournament.join_links.get().code
        if "join" in route.pattern
        else world.shortlink.code,
        "token": world.email.tracking_token,
        "link_key": "none",
        "object_id": 1,
        "content_type_id": 1,
        "id": 1,
        "app_label": "core",
        "url": "nothing-here/",
    }
    values["team_pk"] = world.team[SOCCER].pk
    if route.name == "core:ical_feed":
        values["token"] = world.export_link[SOCCER].token
    return {name: values[name] for name in route.kwarg_names}


def _global_url(route: Route, world: World) -> str:
    if "(?P<" in route.pattern:  # regex routes cannot be filled in by hand
        if route.name:
            return reverse(route.name, kwargs=_global_kwargs(route, world))
        return "/admin/nothing-here/"  # the admin's catch-all
    return url_for(route, _global_kwargs(route, world))


def _global_expected(kind: str, caller: Caller, route: Route, method: str) -> Outcome:
    if kind == G_PUBLIC:
        return Outcome.ALLOW
    if kind == G_DJANGO_ADMIN:
        if route.name in ("admin:login", "admin:logout"):
            return Outcome.ALLOW  # the admin's own sign-in and sign-out pages
        return Outcome.ALLOW if caller.site_admin and not caller.anonymous else Outcome.LOGIN
    if kind == G_LOGOUT:
        return Outcome.LOGIN if method == "post" else Outcome.ALLOW
    if caller.anonymous:
        return Outcome.LOGIN
    if kind == G_SIGNED_IN:
        return Outcome.ALLOW
    if kind == G_REQUEST_DECIDER:
        return Outcome.NOT_FOUND
    if kind == G_JOIN_CODE:
        return Outcome.ALLOW  # the world's own code: the form, or a redirect for a referee
    if kind == G_REGION_ADMIN:
        return Outcome.ALLOW if caller.any_region_admin else Outcome.FORBIDDEN
    assert kind == G_SITE_ADMIN, kind
    return Outcome.ALLOW if caller.site_admin else Outcome.FORBIDDEN


@pytest.mark.parametrize("kind", list(CALLERS))
def test_root_routes_by_caller(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    caller = CALLERS[kind]
    client = new_client(kind, world)

    mismatches = []
    for route in GLOBAL_ROUTES:
        group = _global_kind(route)
        if group in (G_API_TOKEN, G_DEBUG_MEDIA):
            continue  # exercised by their own tests
        url = _global_url(route, world)
        for method in ("get", "post"):
            want = _global_expected(group, caller, route, method)
            response = send(client, method, url)
            note = crash_note(client, response)
            if "logout" in route.name:
                client = new_client(kind, world)  # a POST there signs the client out
            if note:
                mismatches.append(
                    f"SERVER ERROR {method.upper()} {route.label} {url} "
                    f"caller={kind} tournament=root (expected {want.name}): {note}"
                )
                continue
            got = observed_outcome(
                response,
                login_path="/admin/login/" if group == G_DJANGO_ADMIN else "/accounts/login/",
            )
            if "logout" in route.name:
                client = new_client(kind, world)  # a POST there signs the client out
            if group == G_DJANGO_ADMIN and want == Outcome.ALLOW and got != Outcome.LOGIN:
                continue  # past the admin's gate; its own 403s and 404s are the framework's
            if want != got:
                mismatches.append(
                    f"{method.upper()} {route.label} {url}: "
                    f"expected {want.name} ({want.value}), got {got.name}"
                )
    assert not mismatches, f"{kind}:\n" + "\n".join(mismatches)


@pytest.mark.parametrize("kind", list(CALLERS))
def test_the_referee_api_ignores_the_session(kind, settings, tmp_path):
    """A signed-in role is not a credential: only a bearer token opens the referee API."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    client = new_client(kind, world)
    for route in GLOBAL_ROUTES:
        if _global_kind(route) != G_API_TOKEN:
            continue
        url = url_for(route, {})
        allowed = "get" if route.name.endswith("match_detail") else "post"
        refused = "post" if allowed == "get" else "get"
        assert send(client, allowed, url).status_code == 401, (kind, route.label)
        assert send(client, refused, url).status_code == 405, (kind, route.label)
