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

The lists live in the parts of the ``access_matrix_declarations`` package, one module per area;
the route walk, the callers and the expected outcomes in ``access_matrix_helpers.py``.

POSTs send an empty body, and every request runs in a rolled-back savepoint, so a permitted delete
leaves the world intact for the next request. Only allow-vs-deny is checked: allowed means "not a
403, a 404 or a bounce to the login page"; a denial is the exact status the caller should see
(a hidden tournament or a closed page answers a signed-in caller with 404, a visitor with the
login page, the same for a missing slug, #570).
"""

from __future__ import annotations

from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.mixins import CapabilityRequiredMixin, PublicOrMemberMixin
from core.roles import ROLES, Cap
from core.tests.access_matrix_declarations import (
    ANY_OF_CAPS,
    CAPABILITIES,
    EXCEPTIONS,
    G_API_TOKEN,
    G_BALLOT_BOX,
    G_DEBUG_MEDIA,
    G_DJANGO_ADMIN,
    G_JOIN_CODE,
    G_LOGOUT,
    G_PUBLIC,
    G_REGION_ADMIN,
    G_REGION_PEOPLE,
    G_REGION_PUBLIC,
    G_REQUEST_DECIDER,
    G_SIGNED_IN,
    G_SITE_ADMIN,
    GLOBAL,
    MEMBERS,
    PORTAL,
    PUBLIC,
    QUERIES,
    RESCUE,
    SOCCER,
    TOKEN,
    Outcome,
    _global_kind,
)
from core.tests.access_matrix_helpers import (
    CALLERS,
    GLOBAL_ROUTES,
    TOURNAMENT_ROUTES,
    Caller,
    Route,
    World,
    _scope_sport,
    build_world,
    crash_note,
    expected_outcome,
    new_client,
    observed_outcome,
    route_class,
    route_kwargs,
    send,
    url_for,
)
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
)
from inspection.tests.factories import (
    LeagueInspectionFactory,
)
from soccer.tests.factories import (
    ModuleFactory,
)

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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
        ("rescue:stage_runs", {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_VIEW}),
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
    """The matrix tries every staff role; a role added to core/roles.py must be added to CALLERS."""
    assert {c for c in CALLERS if c in ROLES} == set(ROLES)


@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
@pytest.mark.parametrize("kind", list(CALLERS))
def test_tournament_routes_by_caller(kind, public, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(public)
    caller = CALLERS[kind]
    client = new_client(kind, world)

    mismatches = []
    abbrevs = {sport: league.abbrev for sport, league in world.league.items()}
    for route in TOURNAMENT_ROUTES:
        for sport in route.sports:
            bare = url_for(route, route_kwargs(route, world, sport))
            queries = (f"?{q.format(**abbrevs)}" for q in QUERIES.get(route.name, ()))
            for url in (bare, *(bare + query for query in queries)):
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
    # Applying a suggested format resolves a soccer-only league while checking the capability.
    if route.name == "tournament:stage_apply_suggestion":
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
    from soccer.forms import ModuleForm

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
            "documents:type_copy": world.site_type.pk,
            "inspection:library_copy": world.site_checklist.pk,
            "inspection:library_delete": world.site_checklist.pk,
            "interviews:library_copy": world.site_interview_template.pk,
            "rescue_rules:library_edit": world.site_rule_set.pk,
            "rescue_rules:library_copy": world.site_rule_set.pk,
            "rescue_tiles:library_edit": world.site_tile.pk,
            "rescue_tiles:library_copy": world.site_tile.pk,
            "rescue_elements:library_edit": world.site_element.pk,
            "rescue_elements:library_copy": world.site_element.pk,
            "documents:scoring_library_edit": world.site_scoring_graph.pk,
            "documents:scoring_library_copy": world.site_scoring_graph.pk,
            "core:question_detail": world.site_question.pk,
            "core:past_tournament_edit": world.past_tournament.pk,
            "core:past_tournament_delete": world.past_tournament.pk,
        }.get(route.name, world.shortlink.pk),
        "code": world.tournament.join_links.get().code
        if "join" in route.pattern
        else world.shortlink.code,
        "token": world.email.tracking_token,
        "link_key": "none",
        "fmt": "png",  # shortlink_qr: png or svg
        "object_id": 1,
        "content_type_id": 1,
        "id": 1,
        "app_label": "core",
        "url": "nothing-here/",
        "league": "line",  # the league of a new site element type
        "slug": "no-such-region",
        "uid": "00000000-0000-0000-0000-000000000000",  # no election has it
        "row": 1,  # an admin or a request of an institution; the world holds no region
        "rule": "chair_stand",  # an election rule of a region; the world holds no region
        "language": "de",  # script_catalog
        "version": "1",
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
    if kind == G_REGION_PUBLIC:
        return Outcome.NOT_FOUND
    if kind == G_BALLOT_BOX:
        taken = "post" if route.name == "regional:ballot_cast" else "get"
        return Outcome.NOT_FOUND if method == taken else Outcome.ALLOW  # the other is a 405
    if kind == G_JOIN_CODE:
        return Outcome.ALLOW  # the world's own code: the form, or a redirect for a referee
    if caller.anonymous:
        return Outcome.LOGIN
    if kind == G_SIGNED_IN:
        return Outcome.ALLOW
    if kind in (G_REQUEST_DECIDER, G_REGION_PEOPLE):
        return Outcome.NOT_FOUND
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
            if route.name == "metrics" and method == "post":
                # require_safe rejects writes before the staff or scraper credential check.
                assert response.status_code == 405, (kind, response.status_code)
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
        is_team = route.name == "live_api:team"
        url = url_for(route, {"pk": 1} if is_team else {})
        reads = route.name.endswith(("match_detail", "matches"))
        allowed = "put" if is_team else "get" if reads else "post"
        refused = "post" if reads else "get"
        assert send(client, allowed, url).status_code == 401, (kind, route.label)
        assert send(client, refused, url).status_code == 405, (kind, route.label)
