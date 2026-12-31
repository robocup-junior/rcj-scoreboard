"""The access matrix machinery: the route walk, the callers, the world and expectations."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from django.core.files.base import ContentFile
from django.core.signals import request_finished
from django.db import close_old_connections, transaction
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver

from core.fields.types import add_type as add_field_type
from core.ical.links import get_or_create_link
from core.locreq import snapshots, totals
from core.locreq.models import (
    ReqItem,
    ReqItemType,
    ReqLine,
    ReqNode,
    ReqSnapshot,
    ReqTeamEstimate,
)
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import (
    BadgeKind,
    CustomBadge,
    Enquiry,
    JoinLink,
    League,
    Mailing,
    MailTemplate,
    OutboundEmail,
    Qualification,
    Screen,
    ScreenConfig,
    ScreenGroup,
    TeamEvent,
)
from core.roles import REVIEWER_ROLES, ROLES, Cap, Sport
from core.rule_graph.model import empty_graph
from core.team_events.categories import add_category
from core.teams.contact_kinds import add_kind
from core.tests.access_matrix_declarations import (
    BLOCK_OWNER_ROUTES,
    CAPABILITIES,
    EMPTY_POST_404,
    EXCEPTIONS,
    HOST_ONLY_403,
    HUB_SPORTS,
    MEMBERS,
    NEEDS_HUB_SPORT,
    NEEDS_SCHEDULABLE_LEAGUE,
    OBJECT_SPORT_403,
    OBJECT_SPORT_403_ON_POST,
    OBJECT_SPORT_404,
    OBJECT_SPORT_404_ON_POST,
    PORTAL,
    PORTAL_RESCUE_ONLY,
    PUBLIC,
    PUBLIC_POST,
    RESCUE,
    SCREEN_ROWS,
    SOCCER,
    SOCCER_ONLY,
    TEAM_PAGE_ROUTES,
    TEAM_PHOTO_ROUTES,
    TOKEN,
    VIEW_AS_TEAM_CAPS,
    Outcome,
)
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    MailTemplateFactory,
    OutboundEmailFactory,
    PastTournamentFactory,
    PersonFactory,
    RoleFactory,
    ShortLinkFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    make_applicant,
)
from documents.models import ScoringGraph, SubmissionImage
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
from rescue.maps.tile_library.drawing import EMPTY as EMPTY_DRAWING
from rescue.models import RescueElementType, RescueTileDesign
from rescue.rules.models import RescueStageRules
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueRunFactory,
)
from soccer.models import RefereePlanDraft
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    ModuleFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
)
from tests.helpers import make_caller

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
    junior_exec: bool = False  # in the tournament's junior execs group, and nothing else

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
        Caller("junior_exec", junior_exec=True),
        Caller("host", everything=True),
        Caller("region_admin", everything=True, any_region_admin=True),
        Caller("superuser", everything=True, site_admin=True, any_region_admin=True),
    ]
}


# ---------------------------------------------------------------------------
# The world: one of everything a route can point at
# ---------------------------------------------------------------------------

#: A 1x1 red PNG that decodes: the badge sample draws the press kind's artwork.
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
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
    shortlink: object
    volunteer: object
    volunteer_role: object
    past_tournament: object
    qualification: object
    volunteer_request: object
    enquiry: object
    site_question: object  # sent without a tournament
    volunteer_mail: object  # a mail of the volunteer mail record
    export_link: dict  # sport -> an active calendar link of that sport's league
    team_event: dict  # sport -> a team event for that sport's league
    inspection_checklist: object
    rescue_checklist: object  # the same, a rescue one
    site_checklist: object  # a template of the site checklist library
    event_category: object  # a custom (deletable) event category
    field_type: object  # a custom (deletable) field type
    contact_kind: object  # a custom (deletable) contact kind
    badge_kind: object  # a custom (deletable) badge kind
    custom_badge: object  # an other badge of that kind
    venue_node: object  # a league of the venue requirements; nobody is entered as its editor
    venue_line: object  # a line of that league
    venue_teams: object  # the team numbers of one of its divisions
    venue_item: object  # an item of the tournament's item list
    venue_type: object  # the type of that item
    item: dict  # sport -> a document of that sport's league (soccer's has a choice question)
    doc_type: object  # a tournament copy of a site template (for soccer)
    site_type: object  # a template of the site library
    answer_image: object
    review_file: dict  # sport -> an uploaded file of that sport's team for the sport's document
    cabinet_file: object  # a rescue team's Cabinet folder file
    interview: dict  # sport -> the interview of that sport's league
    interview_template: object  # a tournament template for soccer
    site_interview_template: object  # a template of the site interview library
    screen: object  # a saved venue screen in its group, showing ``screen_config``
    screen_group: object
    screen_config: object
    rule_set: object  # the line stage's Rescue rule set (the tournament's copy)
    site_rule_set: object  # the site library rule set that copy was made from
    site_tile: object  # a design of the site Line tile library
    stage_tile: object  # a tile of the line stage's own tile set
    element_type: object  # the tournament's copy of a Line element type
    site_element: object  # the site library type that copy was made from
    site_scoring_graph: object  # a library scoring graph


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


def _screens(tournament, leagues) -> dict:
    config = ScreenConfig.objects.create(tournament=tournament, name="Both leagues")
    config.leagues.set(leagues)
    group = ScreenGroup.objects.create(tournament=tournament, name="Hall")
    group.configs.set([config])
    screen = Screen.objects.create(tournament=tournament, name="Hall left", group=group)
    return {"screen": screen, "screen_group": group, "screen_config": config}


def build_world(public: bool) -> World:
    # On site on, so its desk, points and catering pages are linked and crawled.
    tournament = TournamentFactory(
        is_public=public, checkin_enabled=True, vouchers_enabled=True, asks_dietary=True
    )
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

    line_rules = RescueStageRules.objects.get(stage=line).rule_set
    line_element = RescueElementType.objects.filter(stage=line, league="line").first()
    site_graph = ScoringGraph.objects.create(
        league_kind="soccer_infrared",
        year=2026,
        name="Library graph",
        definition=empty_graph("ranking", "x"),
    )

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
        referee_availability=PersonAvailabilityFactory(referee=referee),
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
        shortlink=ShortLinkFactory(),
        volunteer=PersonFactory(tournament=tournament),
        volunteer_role=RoleFactory(tournament=tournament),
        past_tournament=PastTournamentFactory(),
        qualification=Qualification.objects.create(tournament=tournament, name="First aid"),
        volunteer_request=make_applicant(tournament=tournament),
        # A general enquiry from the public form: everyone who manages volunteers reads it.
        enquiry=Enquiry.objects.create(
            tournament=tournament, source=Enquiry.Source.FORM, from_email="asker@example.org"
        ),
        site_question=Enquiry.objects.create(
            source=Enquiry.Source.FORM, from_email="asker@example.org"
        ),
        volunteer_mail=OutboundEmailFactory(  # the record lists only the mail to volunteers
            tournament=tournament,
            team=None,
            types=[OutboundEmail.Kind.VOLUNTEER, MailTemplate.Purpose.APPLICATION_RECEIVED],
        ),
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
        badge_kind=BadgeKind.objects.create(
            tournament=tournament,
            key="press",
            name="Press",
            artwork=ContentFile(_PNG, name="artwork.png"),
        ),
        custom_badge=CustomBadge.objects.create(tournament=tournament, name="Robin", kind="press"),
        **_venue(tournament),
        item=item,
        doc_type=doc_type,
        site_type=doc_type.source,
        site_checklist=ChecklistTemplateFactory(tournament=None),
        review_file=review_file,
        cabinet_file=CabinetFileFactory(tournament=tournament, team=rl_team),
        interview={SOCCER: InterviewFactory(league=so), RESCUE: InterviewFactory(league=rl)},
        interview_template=InterviewTemplateFactory(tournament=tournament, audience=SOCCER),
        site_interview_template=InterviewTemplateFactory(tournament=None),
        **_screens(tournament, [so, rl]),
        rule_set=line_rules,
        site_rule_set=line_rules.source,
        element_type=line_element,
        site_element=line_element.source,
        site_tile=RescueTileDesign.objects.create(
            name="Tile", kind="drawing", shapes=EMPTY_DRAWING
        ),
        stage_tile=RescueTileDesign.objects.create(
            stage=line, name="Stage tile", kind="drawing", shapes=EMPTY_DRAWING
        ),
        site_scoring_graph=site_graph,
        answer_image=SubmissionImage.objects.create(
            submission=review_file[RESCUE].submission,
            question_id="q",
            file=ContentFile(_PNG, name="answer.png"),
        ),
    )


def _venue(tournament) -> dict:
    """A league of the venue requirements with one of everything its pages name, and what it
    asked for last year."""
    root = ReqNode.objects.create(tournament=tournament, kind=ReqNode.Kind.LEVEL, name="All")
    league = ReqNode.objects.create(
        tournament=tournament, parent=root, kind=ReqNode.Kind.LEAGUE, name="Soccer"
    )
    item_type = ReqItemType.objects.create(tournament=tournament, name="Furniture")
    item = ReqItem.objects.create(tournament=tournament, type=item_type, name="Bench")
    line = ReqLine.objects.create(node=league, item=item, quantity=2)
    teams = ReqTeamEstimate.objects.create(node=league, label="Open", teams_expected=8)
    snapshots.take(totals.load(tournament), league, ReqSnapshot.Kind.LAST_YEAR, "2026", None)
    return {
        "venue_node": league,
        "venue_line": line,
        "venue_teams": teams,
        "venue_item": item,
        "venue_type": item_type,
    }


# What a ``pk`` kwarg means, by where it sits in the pattern (first match wins).
_PK_KINDS = [
    ("/venue/items/<int:pk>/", "venue_item"),
    ("/venue/item-types/<int:pk>/", "venue_type"),
    ("/venue/lines/<int:pk>/", "venue_line"),
    ("/venue/teams/<int:pk>/", "venue_teams"),
    ("/venue/<int:pk>/", "venue_node"),
    ("/documents/types/<int:pk>/", "doc_type"),
    ("/documents/<int:pk>/", "item"),
    ("/interviews/templates/<int:pk>/", "interview_template"),
    ("/screens/groups/<int:pk>/", "screen_group"),
    ("/screens/configurations/<int:pk>/", "screen_config"),
    ("/screens/<int:pk>/", "screen"),
    ("/interviews/<int:pk>/", "interview"),
    ("/inspection/checklists/<int:pk>/", "inspection_checklist"),
    ("/calendar/links/<int:pk>/", "export_link"),
    ("/team-events/<int:pk>/", "team_event"),
    ("/people/applications/mail/<int:pk>/", "volunteer_mail"),
    ("/people/applications/<int:pk>/", "volunteer_request"),
    ("/referees/join-links/<int:pk>/", "join_link"),
    ("/people/join-links/<int:pk>/", "join_link"),
    ("/event-categories/<int:pk>/", "event_category"),
    ("/field-types/<int:pk>/", "field_type"),
    ("/contact-kinds/<int:pk>/", "contact_kind"),
    ("/badges/kinds/<int:pk>/", "badge_kind"),
    ("/badges/other/<int:pk>/", "custom_badge"),
    ("/people/roles/<int:pk>/", "volunteer_role"),
    ("/people/qualifications/<int:pk>/", "qualification"),
    ("/people/<int:pk>/", "volunteer"),
    ("/stages/<int:pk>/", "stage"),
    ("/teams/<int:pk>/", "team"),
    ("/fields/locations/<int:pk>/", "field"),
    ("/fields/<int:pk>/", "field"),
    ("/overlay/<int:pk>/", "field"),
    ("/referees/<int:pk>/", "referee"),
    ("/mail/enquiries/<int:pk>/", "enquiry"),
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
            "email": world.email,
            "draft": world.draft,
            "template": world.template,
            "module": world.module,
            "volunteer": world.volunteer,
            "volunteer_role": world.volunteer_role,
            "qualification": world.qualification,
            "volunteer_request": world.volunteer_request,
            "enquiry": world.enquiry,
            "volunteer_mail": world.volunteer_mail,
            "join_link": world.tournament.join_links.get(),
            "export_link": world.export_link[sport],
            "team_event": world.team_event[sport],
            "event_category": world.event_category,
            "field_type": world.field_type,
            "inspection_checklist": (
                world.rescue_checklist if sport == RESCUE else world.inspection_checklist
            ),
            "contact_kind": world.contact_kind,
            "badge_kind": world.badge_kind,
            "custom_badge": world.custom_badge,
            "venue_node": world.venue_node,
            "venue_line": world.venue_line,
            "venue_teams": world.venue_teams,
            "venue_item": world.venue_item,
            "venue_type": world.venue_type,
            "item": world.item[sport],
            "doc_type": world.doc_type,
            "interview": world.interview[sport],
            "interview_template": world.interview_template,
            "screen": world.screen,
            "screen_group": world.screen_group,
            "screen_config": world.screen_config,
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
        "code": world.screen.code if "/screen/" in path else world.match.code,
        "ref": str(world.match.number),
        "rest": "edit/",
        "mr_pk": world.match_referee.pk,
        "cid": world.referee_conflict.pk,
        "draft_pk": world.referee_plan_draft.pk,
        "run_pk": world.run[stage_kind].pk if stage_kind in world.run else None,
        "map_pk": world.map.get(stage_kind, world.map[RESCUE_STAGE_TYPE_LINE]).pk,
        "league": world.league[sport].pk,
        "number": world.match.number if "/matches/" in path else world.robot.number,
        "rule_set": world.rule_set.pk,
        "element": world.element_type.pk,
        "tile": world.stage_tile.pk,
        "module_pk": world.module.pk,
        "photo_pk": world.photo.pk,
        "key": "introduction" if "/form/texts/" in path else world.answer_image.access_key,
        "file": world.badge_kind.artwork.name,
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
        "in a part of core/tests/access_matrix_declarations/"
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
    if (
        outcome is Outcome.ALLOW
        and route.name in SCREEN_ROWS
        and not all(Cap.SCREENS_MANAGE in caller.caps(sp) for sp in (SOCCER, RESCUE))
    ):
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
    if (
        route.name
        in ("tournament:venue_screen", "tournament:saved_screen", "tournament:show_display")
        and not public
    ):
        # Even a TV signed in as a host stops showing a tournament that goes private.
        return Outcome.NOT_FOUND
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
    if caller.anonymous and route.name == "tournament:volunteer_form":
        return Outcome.ALLOW  # the form, sent once the e-mail address is confirmed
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
