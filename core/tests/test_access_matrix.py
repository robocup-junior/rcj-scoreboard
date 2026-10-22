"""The access matrix: every URL pattern x method x caller x tournament visibility (#347).

The URL resolver is walked, so a new route cannot ship without a decision:

* a ``CapabilityRequiredMixin`` view is expected to admit exactly the callers that hold its
  ``required_caps`` (in the league's sport, else ``capability_sport``, else anywhere), worked
  out here from ``core/roles.py`` -- the registry is the matrix;
* a ``PublicOrMemberMixin`` view must be listed in ``PUBLIC``, so making a page public is a
  visible, reviewed change;
* object-dependent views (assigned referee, reviewer rows, ...) are in ``EXCEPTIONS`` with their
  own rule, team-link and key views in ``TOKEN``, root-mounted routes in ``GLOBAL``;
* any other route fails ``test_every_route_is_classified``, naming the route.

POSTs send an empty body, and every request runs in a rolled-back savepoint, so a permitted delete
leaves the world intact for the next request. Only allow-vs-deny is checked: allowed means "not a
403, a 404 or a bounce to the login page"; a denial is the exact status the caller should see
(private tournaments answer a visitor with 404, a public one with the login page).
"""

from __future__ import annotations

import datetime
import enum
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import pytest
from django.core.files.base import ContentFile
from django.core.signals import request_finished
from django.db import close_old_connections, transaction
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import League
from core.roles import REVIEWER_ROLE, ROLES, Cap, Sport
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    MailTemplateFactory,
    OutboundEmailFactory,
    ShortLinkFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.documents import RescueDocumentAnswerImage
from rescue.models import RescueRankingConfig
from rescue.tests.factories import (
    CabinetFileFactory,
    RescueDocumentConfigFactory,
    RescueDocumentFileFactory,
    RescueFieldFactory,
    RescueMapFactory,
    RescueMazeMapFactory,
    RescueReservationFactory,
    RescueReservationSlotFactory,
    RescueRoundFactory,
    RescueRunFactory,
    RescueTeamDocumentFactory,
    RescueTeamProfileFactory,
    SurveyAnswerFactory,
    SurveyFactory,
    SurveyFileAnswerFactory,
)
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    LeagueInspectionProfileFactory,
    MatchFactory,
    MatchRefereeFactory,
    ModuleFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RobotFactory,
    RobotPhotoFactory,
    make_soccer_stage,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

SOCCER, RESCUE = Sport.SOCCER.value, Sport.RESCUE.value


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
        "tournament:stage_edit",
        "tournament:stage_delete",
        "tournament:stage_create_next",
    }
)

# Pages anyone who may see the tournament opens: a visitor on a public one, any signed-in
# account on a private one. Must match the views built on PublicOrMemberMixin, both ways.
PUBLIC = frozenset(
    {
        "tournament:dashboard",
        "tournament:league_list",
        "tournament:league_detail",
        "tournament:entry_list",
        "tournament:team_list",
        "tournament:team_list_all",
        "tournament:field_list",
        "tournament:field_detail",
        "tournament:referee_list",
        "tournament:referee_detail",
        "tournament:referee_matches",
        "soccer:next_matches",
        "soccer:league_next_matches",
        "soccer:league_standings",
        "soccer:stage_standings",
        "rescue:landing",
        "rescue:league",
        "rescue:stage",
        "rescue:stage_ranking",
        "rescue:stage_ranking_print",
    }
)

# Public pages whose POST is gated inline on a capability in the page's league (they do not use
# ``required_caps``). Anyone lacking it, a visitor included, gets a 403.
PUBLIC_POST = {"rescue:stage_ranking": Cap.LEAGUE_CONFIGURE}

# Views that, once the gate lets a caller in, look up an object named in the POST body and 404
# when an empty POST names none. For them "allowed" is a 404 on POST; a denied caller still sees
# the gate's own 403 / login redirect, so the two stay apart.
EMPTY_POST_404 = frozenset(
    {
        "soccer:robot_module_attach",  # module_pk
        "rescue:document_config_teams",  # team_pk
        "rescue:stage_schedule",  # action
        "rescue:document_review_assignments",  # block / reviewer
        "rescue:document_review_status",  # team_pk
    }
)

# Capability views that, past the gate, 404 an object belonging to a sport where the caller lacks
# the capability (a committee only reads mail sent to teams of its sport). The world's one email
# goes to a soccer team.
OBJECT_SPORT_404 = {"tournament:mail_detail": (Cap.MAIL_SEND, SOCCER)}

# The portal link of one team, or a document image's unguessable key, is the whole credential:
# no visibility check, no sign-in, identical for every caller. A wrong token is a 404.
TOKEN = frozenset(
    {
        "rescue:team_portal_home",
        "rescue:team_cabinet",
        "rescue:team_cabinet_file",
        "rescue:team_document",
        "rescue:team_document_upload_image",
        "rescue:team_survey",
        "rescue:team_reservation",
        "rescue:document_answer_image",
    }
)


@dataclass(frozen=True)
class Rule:
    """Who gets past a view whose gate is not a plain ``required_caps``."""

    allows: Callable[[Caller, World], bool]
    why: str
    denied: Outcome = Outcome.FORBIDDEN
    get_only: bool = False  # the gate sits in get(); there is no post(), so POST answers 405


def _holds(caller, cap, sport):
    return cap in caller.caps(sport)


def _can_edit_match(caller, world):
    return _holds(caller, Cap.RESULTS_ENTER, SOCCER) or caller.assigned_referee


def _reviews_or_configures_docs(caller, world):
    return bool(caller.caps(RESCUE) & {Cap.RESCUE_DOCS_CONFIGURE, Cap.RESCUE_DOCS_REVIEW})


_REFEREE_ASSIGN = Rule(
    lambda c, w: _holds(c, Cap.REFEREES_MANAGE, SOCCER),
    "referees.manage in the match's league (view overrides has_required_role)",
)
_MATCH_EDIT = Rule(
    _can_edit_match, "results.enter in the match's league, or an active referee of this match"
)
_DOCS = Rule(
    _reviews_or_configures_docs,
    "rescue.documents.configure or rescue.documents.review in the league",
)

EXCEPTIONS: dict[str, Rule] = {
    "soccer:match_edit": _MATCH_EDIT,
    "soccer:match_referee_app": _MATCH_EDIT,
    "soccer:match_referee_app_revoke": _MATCH_EDIT,
    "soccer:match_referee_assign": _REFEREE_ASSIGN,
    "soccer:match_referee_remove": _REFEREE_ASSIGN,
    "rescue:document_review_queue": _DOCS,
    "rescue:document_review_team": _DOCS,
    "rescue:document_review_file": _DOCS,
    "tournament:my_matches": Rule(
        lambda c, w: c.referee_linked,
        "the caller is a referee of this tournament (404 for everyone else, hosts too)",
        denied=Outcome.NOT_FOUND,
        get_only=True,
    ),
    "rescue:my_reviews": Rule(
        lambda c, w: c.reviewer_rows,
        "the caller has a document reviewer row (404 for everyone else, hosts too)",
        denied=Outcome.NOT_FOUND,
    ),
}

# Root-mounted routes: name -> how they are gated.
G_PUBLIC = "public"  # no gate
G_LOGOUT = "logout"  # POST signs out and goes to the login page; GET is a 405
G_REGION_ADMIN = "region admin"  # admin of some region, or a site admin
G_SITE_ADMIN = "site admin"  # superuser
G_DJANGO_ADMIN = "django admin"  # is_staff, framework-owned
G_API_TOKEN = "api token"  # Authorization: Bearer, never the session
G_DEBUG_MEDIA = "debug media"  # only mounted under DEBUG

GLOBAL = {
    "healthz": G_PUBLIC,
    "core:home": G_PUBLIC,
    "core:mail_click": G_PUBLIC,  # tracking link, token in the URL
    "core:mail_open": G_PUBLIC,  # tracking pixel, token in the URL
    "core:shortlink_redirect": G_PUBLIC,
    "referee_app_link": G_PUBLIC,  # app-store fallback page
    "android_assetlinks": G_PUBLIC,
    "apple_app_site_association": G_PUBLIC,
    "accounts:login": G_PUBLIC,
    "accounts:login_sent": G_PUBLIC,
    "accounts:verify": G_PUBLIC,
    "accounts:logout": G_LOGOUT,
    "core:tournament_create": G_REGION_ADMIN,
    "core:catigoal_import": G_REGION_ADMIN,
    "core:catigoal_import_confirm": G_REGION_ADMIN,
    "core:shortlink_list": G_SITE_ADMIN,
    "core:shortlink_create": G_SITE_ADMIN,
    "core:shortlink_edit": G_SITE_ADMIN,
    "core:shortlink_delete": G_SITE_ADMIN,
    "soccer_api:match_detail": G_API_TOKEN,
    "soccer_api:match_result": G_API_TOKEN,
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
    referee_linked: bool = False
    assigned_referee: bool = False
    site_admin: bool = False
    any_region_admin: bool = False

    def caps(self, sport: str | None) -> frozenset[Cap]:
        """Capabilities in a league of ``sport`` (``None``: anywhere in the tournament)."""
        if self.everything:
            return frozenset(Cap)
        held: set[Cap] = set()
        for key in self.roles:
            if sport in (None, ROLES[key].sport):
                held |= ROLES[key].caps
        if self.reviewer_rows and sport in (None, RESCUE):
            held |= ROLES[REVIEWER_ROLE].caps
        return frozenset(held)


CALLERS = {
    c.kind: c
    for c in [
        Caller("anon", anonymous=True),
        Caller("inactive_host", anonymous=True),
        Caller("inactive_superuser", anonymous=True),
        Caller("viewer"),
        Caller("foreign_admin", any_region_admin=True),
        Caller("scorer", roles=("rescue.judge", "soccer.scorekeeper")),
        *(
            Caller(key, roles=(key,), reviewer_rows=key == REVIEWER_ROLE)  # grant mirrors rows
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
    field: object
    field_availability: object
    robot: object
    module: object
    photo: object
    email: object
    template: object
    rescue_field: object
    rescue_round: object
    profile: object
    document_file: object
    answer_image: object
    cabinet_file: object
    survey: object
    survey_file: object
    reservation: object
    slot: object
    shortlink: object


def build_world(public: bool, *, disclose_rankings: bool = True) -> World:
    tournament = TournamentFactory(is_public=public)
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
    LeagueInspectionProfileFactory(league=so)
    rl.fields.add(field)

    def rescue_stage(stage_type):
        return StageFactory(league=rl, league_app=RESCUE_APP_LABEL, stage_type=stage_type)

    line = rescue_stage(RESCUE_STAGE_TYPE_LINE)
    maze = rescue_stage(RESCUE_STAGE_TYPE_MAZE)
    simulation = rescue_stage(RESCUE_STAGE_TYPE_SIMULATION)
    challenge = rescue_stage(RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE)
    RescueRankingConfig.objects.create(stage=line, disclose=disclose_rankings)
    line_map = RescueMapFactory(stage=line, is_finished=True)
    maze_map = RescueMazeMapFactory(stage=maze, is_finished=True)
    rl_team = TeamFactory(league=rl)
    profile = RescueTeamProfileFactory(team=rl_team)
    RescueDocumentConfigFactory(league=rl)
    document = RescueTeamDocumentFactory(profile=profile)
    survey = SurveyFactory(tournament=tournament, leagues=[rl])
    reservation = RescueReservationFactory(tournament=tournament, teams=[rl_team])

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
        field=field,
        field_availability=FieldAvailabilityFactory(field=field),
        robot=robot,
        module=ModuleFactory(tournament=tournament, robot=robot),
        photo=RobotPhotoFactory(robot=robot),
        email=OutboundEmailFactory(tournament=tournament, team=so_team),
        template=MailTemplateFactory(tournament=tournament),
        rescue_field=RescueFieldFactory(tournament=tournament),
        rescue_round=RescueRoundFactory(tournament=tournament),
        profile=profile,
        document_file=RescueDocumentFileFactory(document=document),
        answer_image=RescueDocumentAnswerImage.objects.create(
            document=document, question_id="q", file=ContentFile(_PNG, name="answer.png")
        ),
        cabinet_file=CabinetFileFactory(tournament=tournament, team=rl_team),
        survey=survey,
        survey_file=SurveyFileAnswerFactory(
            answer=SurveyAnswerFactory(survey=survey, team=rl_team)
        ),
        reservation=reservation,
        slot=RescueReservationSlotFactory(reservation=reservation),
        shortlink=ShortLinkFactory(),
    )


# What a ``pk`` kwarg means, by where it sits in the pattern (first match wins).
_PK_KINDS = [
    ("/stages/<int:pk>/", "stage"),
    ("/teams/<int:pk>/", "team"),
    ("/rescue/fields/<int:pk>/", "rescue_field"),
    ("/fields/<int:pk>/", "field"),
    ("/referees/<int:pk>/", "referee"),
    ("/rounds/<int:pk>/", "rescue_round"),
    ("/mail/sent/<int:pk>/", "email"),
    ("/mail/templates/<int:pk>/", "template"),
    ("/modules/<int:pk>/", "module"),
    ("/surveys/<int:pk>/", "survey"),
    ("/reservations/<int:pk>/", "reservation"),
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
            "rescue_field": world.rescue_field,
            "field": world.field,
            "referee": world.referee,
            "rescue_round": world.rescue_round,
            "email": world.email,
            "template": world.template,
            "module": world.module,
            "survey": world.survey,
            "reservation": world.reservation,
        }[kind].pk

    def file_pk():
        if "/review/" in path:
            return world.document_file.pk
        if "/answers/files/" in path:
            return world.survey_file.pk
        return world.cabinet_file.pk

    values = {
        "slug": world.tournament.slug,
        "abbrev": world.league[sport].abbrev,
        "eid": world.entry[sport].pk,
        "aid": (world.field_availability if "/fields/" in path else world.referee_availability).pk,
        "code": world.match.code,
        "mr_pk": world.match_referee.pk,
        "run_pk": world.run[stage_kind].pk if stage_kind in world.run else None,
        "map_pk": world.map.get(stage_kind, world.map[RESCUE_STAGE_TYPE_LINE]).pk,
        "number": world.robot.number,
        "module_pk": world.module.pk,
        "photo_pk": world.photo.pk,
        "survey_pk": world.survey.pk,
        "reservation_pk": world.reservation.pk,
        "slot_pk": world.slot.pk,
        "token": world.profile.access_token,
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
            kwargs[name] = file_pk()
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


def _scope_sport(route: Route, league_sport: str | None) -> str | None:
    """The sport a capability view checks in: its league's, else its ``capability_sport``."""
    view = route.view
    resolves_league = (
        issubclass(view, LeagueScopedMixin)
        or view.capability_league is not CapabilityRequiredMixin.capability_league
    )
    return league_sport if resolves_league else view.capability_sport


def route_class(route: Route) -> str:
    """``token`` / ``exception`` / ``public`` / ``capability``, or raise naming the route."""
    view = route.view
    assert view is not None, f"{route.label}: a function view; classify it in the matrix"
    if route.name in TOKEN:
        return "token"
    if route.name in EXCEPTIONS:
        return "exception"
    if route.name in PUBLIC:
        return "public"
    if issubclass(view, CapabilityRequiredMixin):
        return "capability"
    raise AssertionError(
        f"{route.label} ({view.__module__}.{view.__name__}) is not classified: give the view "
        "`required_caps` (CapabilityRequiredMixin) or list it in PUBLIC, EXCEPTIONS or TOKEN "
        "in core/tests/test_access_matrix.py"
    )


def expected_outcome(
    route: Route, caller: Caller, method: str, *, public: bool, sport: str | None, world: World
) -> Outcome:
    outcome = _gate_outcome(route, caller, method, public=public, sport=sport, world=world)
    if outcome is Outcome.ALLOW and method == "POST" and route.name in EMPTY_POST_404:
        return Outcome.NOT_FOUND
    if outcome is Outcome.ALLOW and method == "GET" and route.name in OBJECT_SPORT_404:
        cap, object_sport = OBJECT_SPORT_404[route.name]
        if cap not in caller.caps(object_sport):
            return Outcome.NOT_FOUND
    return outcome


def _gate_outcome(
    route: Route, caller: Caller, method: str, *, public: bool, sport: str | None, world: World
) -> Outcome:
    klass = route_class(route)
    if klass == "token":
        return Outcome.ALLOW
    if caller.anonymous and not public:
        return Outcome.NOT_FOUND
    if klass == "public":
        inline = PUBLIC_POST.get(route.name) if method == "POST" else None
        if inline and inline not in caller.caps(sport):
            return Outcome.FORBIDDEN
        return Outcome.ALLOW
    if caller.anonymous:
        return Outcome.LOGIN
    if klass == "exception":
        rule = EXCEPTIONS[route.name]
        if rule.get_only and method != "GET":
            return Outcome.ALLOW
        return Outcome.ALLOW if rule.allows(caller, world) else rule.denied
    return (
        Outcome.ALLOW
        if _declared_cap(route.view, method) in caller.caps(_scope_sport(route, sport))
        else Outcome.FORBIDDEN
    )


def observed_outcome(response, *, login_path="/accounts/login/") -> Outcome:
    if response.status_code == 403:
        return Outcome.FORBIDDEN
    if response.status_code == 404:
        return Outcome.NOT_FOUND
    if response.status_code == 302 and urlsplit(response["Location"]).path == login_path:
        return Outcome.LOGIN
    return Outcome.ALLOW


def send(client: Client, method: str, url: str):
    """One request in a savepoint that is rolled back, so a permitted POST deletes nothing."""
    with transaction.atomic():
        response = getattr(client, method)(url, {})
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
        if is_public_view and klass != "public" and klass != "token":
            problems.append(f"{route.label}: PublicOrMemberMixin view missing from PUBLIC")
        if klass == "public" and not is_public_view:
            problems.append(f"{route.label}: in PUBLIC but not a PublicOrMemberMixin view")
        if klass == "capability" and view.required_caps is None:
            problems.append(f"{route.label}: CapabilityRequiredMixin view without required_caps")
        if klass in ("exception", "token") and issubclass(view, CapabilityRequiredMixin):
            problems.append(f"{route.label}: plain capability view listed in {klass.upper()}")
    for route in GLOBAL_ROUTES:
        if _global_kind(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from GLOBAL")
    names = {r.name for r in TOURNAMENT_ROUTES}
    for table, label in ((PUBLIC, "PUBLIC"), (TOKEN, "TOKEN"), (set(EXCEPTIONS), "EXCEPTIONS")):
        problems += [f"{label} names no route: {n}" for n in sorted(table - names)]
    problems += [
        f"GLOBAL names no route: {n}" for n in sorted(set(GLOBAL) - {r.name for r in GLOBAL_ROUTES})
    ]
    assert not problems, "\n" + "\n".join(problems)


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


# 405 as well: a view with no handler for the method answers before it looks anything up.
_NOTHING_THERE = (404, 405)


@pytest.mark.parametrize("kind", ["anon", "host", "superuser"])
def test_an_unknown_tournament_is_a_404_everywhere(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    client = new_client(kind, world)
    wrong = []
    for route in TOURNAMENT_ROUTES:
        for sport in route.sports:
            kwargs = {**route_kwargs(route, world, sport), "slug": "no-such-tournament"}
            for method in ("get", "post"):
                response = send(client, method, url_for(route, kwargs))
                if response.status_code not in _NOTHING_THERE:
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


@pytest.mark.parametrize("kind", list(CALLERS))
def test_an_undisclosed_ranking_is_staff_only(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True, disclose_rankings=False)
    caller = CALLERS[kind]
    client = new_client(kind, world)
    sees = Cap.RANKING_VIEW_UNDISCLOSED in caller.caps(RESCUE) and not caller.anonymous
    wrong = []
    for route in TOURNAMENT_ROUTES:
        if route.name not in ("rescue:stage_ranking", "rescue:stage_ranking_print"):
            continue
        url = url_for(route, route_kwargs(route, world, RESCUE))
        got = observed_outcome(send(client, "get", url))
        if got != (Outcome.ALLOW if sees else Outcome.NOT_FOUND):
            wrong.append(f"GET {route.label} {url}: {got.name}")
    assert not wrong, f"{kind}:\n" + "\n".join(wrong)


# A survey that reaches every team (no league targeted) also reaches the soccer teams, so only
# hosts and admins manage it; a committee holds the capability but not this survey.
_SURVEY_ROUTES = ("rescue:survey_edit", "rescue:survey_answers", "rescue:survey_answer_file")


@pytest.mark.parametrize("kind", list(CALLERS))
def test_a_survey_for_every_team_is_host_only(kind, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    open_survey = SurveyFactory(tournament=world.tournament)  # untargeted
    world.survey = open_survey
    world.survey_file = SurveyFileAnswerFactory(
        answer=SurveyAnswerFactory(survey=open_survey, team=world.team[RESCUE])
    )
    caller = CALLERS[kind]
    client = new_client(kind, world)
    wrong = []
    for route in TOURNAMENT_ROUTES:
        if route.name not in _SURVEY_ROUTES:
            continue
        url = url_for(route, route_kwargs(route, world, RESCUE))
        want = (
            Outcome.LOGIN
            if caller.anonymous
            else Outcome.ALLOW
            if caller.everything
            else Outcome.FORBIDDEN
        )
        got = observed_outcome(send(client, "get", url))
        if got != want:
            wrong.append(f"GET {route.label} {url}: expected {want.name}, got {got.name}")
    assert not wrong, f"{kind}:\n" + "\n".join(wrong)


# --- root-mounted routes -----------------------------------------------------


def _global_kwargs(route: Route, world: World) -> dict:
    values = {
        "pk": world.shortlink.pk,
        "code": world.shortlink.code,
        "token": world.email.tracking_token,
        "link_key": "none",
        "object_id": 1,
        "content_type_id": 1,
        "id": 1,
        "app_label": "core",
        "url": "nothing-here/",
    }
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
