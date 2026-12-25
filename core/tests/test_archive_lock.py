"""The archive lock over every route the resolver knows (#45, #213).

The routes, the world they point at and the callers are the access matrix's
(``core/tests/access_matrix_helpers.py``), so both suites walk the same list. This module
adds what archiving does to each route, and ``test_every_route_has_an_archive_rule``
fails, naming the route, for an exception that is not listed here:

* ``ALLOWED``: views that set ``allow_when_archived``, with the reason; every other tournament
  route answers 423 to each unsafe method it handles when archived;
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

# ``allow_when_archived = True``: a POST that must keep working on an archived tournament.
ALLOWED = {
    "tournament:archive": "the archive switch itself: an organizer must be able to unarchive",
    "tournament:archive_delete_kept": "deletes what an archive kept while deleting personal data was switched off; refuses on a live tournament and writes nothing while the switch is off",
    "tournament:volunteer_form": 'answers "closed" itself on an archived tournament; a late request is refused under the lock',
    "tournament:volunteer_data": "a volunteer can still withdraw a consent answer; a new answer is not taken (test_consent_pages)",
    "soccer:match_code_redirect": "redirects an old match code to its number; writes nothing",
    "soccer:match_code_redirect_path": "redirects an old match code to its number; writes nothing",
    "soccer:dashboard_jump_to_match": "looks a match code up and redirects; writes nothing",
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
R_IMPORT = "CatiGoal: the import raises ImportConflict (tests below)"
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
    "accounts:login": R_NONE,
    "accounts:login_sent": R_NONE,
    "accounts:verify": R_NONE,
    "accounts:logout": R_NONE,
    # "Run now" runs the scheduler's commands, which pass over live tournaments only.
    "core:mail_sending": R_NONE,
    "core:shortlink_list": R_NONE,
    "core:shortlink_create": R_NONE,  # site-wide short links, not tournament rows
    "core:shortlink_edit": R_NONE,
    "core:shortlink_delete": R_NONE,
    "core:shortlink_qr": R_NONE,
    "documents:types": R_NONE,  # the site template library, not tournament rows
    "documents:types_export": R_NONE,
    "documents:type_edit": R_NONE,
    "inspection:library": R_NONE,  # the site checklist library, not tournament rows
    "core:checkin_points": R_NONE,  # the site's default check-in points, not tournament rows
    "inspection:library_edit": R_NONE,
    "rescue_rules:library": R_NONE,  # the site Rescue rule set library, not tournament rows
    "rescue_rules:library_edit": R_NONE,
    "rescue_rules:library_copy": R_NONE,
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
    "core:mail_open": R_TELEMETRY,
    "core:mail_click": R_TELEMETRY,
    "core:notify_manage": R_PRIVACY,
    "core:notify_confirm": R_PRIVACY,
    "core:notify_follow": R_PRIVACY,
    "core:join": R_NONE,  # the code entry form; writes nothing
    "core:join_code": R_JOIN,
    "core:organizer_request_create": R_NONE,  # a request, not a tournament row
    "core:organizer_request_list": R_NONE,
    "core:organizer_request_review": R_NEW,  # approving creates a new tournament
    "core:sport_order": R_NONE,  # the user's own sidebar order, not tournament rows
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


DOCUMENT_NAMESPACES = ("documents:", "cabinet:", "portal:")


def test_every_route_has_an_archive_rule():
    """A route the archive lock cannot see, or that opts out unlisted, fails here, by name."""
    problems = []
    for route in TOURNAMENT_ROUTES:
        view = route.view
        if view is None:
            problems.append(f"{route.label}: a function view; the archive lock cannot see it")
            continue
        unsafe = unsafe_methods(view)
        opted_out = getattr(view, "allow_when_archived", False)
        allowed = route.name in ALLOWED
        if opted_out and not allowed:
            problems.append(f"{route.label}: sets allow_when_archived but is not in ALLOWED")
        if allowed and not opted_out:
            problems.append(f"{route.label}: in ALLOWED but does not set allow_when_archived")
        if allowed and not unsafe:
            problems.append(f"{route.label}: in ALLOWED but handles no unsafe method")
        if allowed and route.name.startswith(DOCUMENT_NAMESPACES):
            problems.append(f"{route.label}: a documents write may not opt out")
        if unsafe and not issubclass(
            view, (RoleRequiredMixin, PublicOrMemberMixin, TeamPortalMixin)
        ):
            problems.append(f"{route.label}: handles {', '.join(unsafe)} outside every lock point")
    for route in GLOBAL_ROUTES:
        if _root_rule(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from ROOT")
    for label, table, routes in (
        ("ALLOWED", ALLOWED, TOURNAMENT_ROUTES),
        ("ROOT", ROOT, GLOBAL_ROUTES),
    ):
        unknown = sorted(set(table) - {r.name for r in routes})
        problems += [f"{label} names no route: {n}" for n in unknown]
    assert not problems, "\n" + "\n".join(problems)


def test_inventory_sees_the_whole_resolver():
    """Every app's routes are in the walk, the admin included, so none can slip past."""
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


# Routes no world caller may write to, with the writer the sanity checks use instead.
OWN_WRITERS = {"tournament:registration": _international_approver}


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
