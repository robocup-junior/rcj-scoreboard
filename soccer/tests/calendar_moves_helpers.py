"""Calendar world, request helpers and fixtures shared by the ``test_calendar_moves*`` modules."""

import contextlib
import datetime
import inspect
import json

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.tests.factories import TeamFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25
from tests.audit_guard import check_before_rollback
from tests.calendar_tokens import with_tokens
from tests.facets import forget_cached_state

MIN25 = datetime.timedelta(minutes=25)


def api(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def minutes(h, m=0):
    return h * 60 + m


def play(stage, tournament, start, field, home, away, **kwargs):
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=at(tournament, *start),
        field=field,
        duration=MIN25,
        **kwargs,
    )


def _world(tournament, league, stage):
    slot_25(tournament)
    f1 = open_field(tournament, name="Table 1")
    f2 = open_field(tournament, name="Table 2")
    teams = {n: TeamFactory(league=league, name=n) for n in "ABCDEF"}
    w = type("W", (), {})()
    w.t, w.league, w.stage, w.f1, w.f2, w.teams = tournament, league, stage, f1, f2, teams
    # m (C-D) at 09:00 on Table 2; o (A-B) at 09:00 on Table 1: the swap target;
    # x (C-E) at 09:50 on Table 1: C is busy there, so Table 2 at 09:50 is red for m.
    w.m = play(stage, tournament, (9, 0), f2, teams["C"], teams["D"])
    w.o = play(stage, tournament, (9, 0), f1, teams["A"], teams["B"])
    w.x = play(stage, tournament, (9, 50), f1, teams["C"], teams["E"])
    return w


@pytest.fixture
def w(tournament, league, stage):
    return _world(tournament, league, stage)


def marks(host_client, w, match, **extra):
    day = w.t.start_date.isoformat()
    r = host_client.get(
        api("calendar_marks", w.t), {"kind": "match", "id": match.pk, "days": day, **extra}
    )
    assert r.status_code == 200, r.content
    data = r.json()
    return data, {(m["table"], m["start"]): m for m in data["marks"]}


def post(client, url, payload):
    return client.post(
        url, json.dumps(with_tokens(payload, client, url)), content_type="application/json"
    )


def move_payload(w, match, start, field, **extra):
    match.refresh_from_db()
    day = w.t.start_date.isoformat()
    return {
        "match": match.pk,
        "version": match.version,
        "start": f"{day}T{start}",
        "table": field.pk,
        **extra,
    }


def swap_payload(a, b, **extra):
    a.refresh_from_db()
    b.refresh_from_db()
    return {"a": a.pk, "b": b.pk, "versions": {"a": a.version, "b": b.version}, **extra}


def make_interview(w):
    event = TeamEvent.objects.create(
        tournament=w.t,
        name="Interview",
        kind="interview",
        starts_at=at(w.t, 14),
        ends_at=at(w.t, 14, 30),
        published_at=timezone.now(),
    )
    event.teams.set([w.teams["D"]])
    return event


@pytest.fixture
def interview(w):
    return make_interview(w)


@contextlib.contextmanager
def undone():
    """Run one variant of a scenario, then roll its writes back so the next starts clean."""
    with transaction.atomic():
        yield
        check_before_rollback()
        transaction.set_rollback(True)


def _needs(function):
    """The fixtures a function asks for: its parameters without a default."""
    parameters = inspect.signature(function).parameters
    return [name for name, p in parameters.items() if p.default is p.empty]


def _arguments(function, given, built, fixtures, lazy):
    """The arguments for one variant: its own case values, then the fixtures it names."""

    def resolve(name):
        if name not in built:
            if name in lazy:
                built[name] = lazy[name](**{p: resolve(p) for p in _needs(lazy[name])})
            elif name == "interview":
                built[name] = make_interview(fixtures["w"])
            else:
                built[name] = fixtures[name]
        return built[name]

    args = dict(given)
    for name, parameter in inspect.signature(function).parameters.items():
        if name not in args and parameter.default is parameter.empty:
            args[name] = resolve(name)
    return args


class Group:
    """Variants that share one built fixture: ``Group("name", [variants])`` builds the ``lazy``
    fixture ``name`` once (inside its own rollback) and each member runs on it, rolled back
    after it, instead of every member building it again."""

    def __init__(self, shared, variants):
        self.shared, self.variants = shared, variants


def _reload(value, depth=0):
    if hasattr(value, "refresh_from_db") and getattr(value, "pk", None) is not None:
        value.refresh_from_db()
    elif depth < 2 and isinstance(value, (list, tuple)):
        for item in value:
            _reload(item, depth + 1)
    elif depth < 2 and hasattr(value, "__dict__") and not callable(value):
        for item in vars(value).values():
            _reload(item, depth + 1)


def _run_one(variant, fixtures, lazy, refresh, shared):
    w = fixtures.get("w")
    function, given = variant if isinstance(variant, tuple) else (variant, {})
    with undone(), pytest.MonkeyPatch.context() as patch:
        # one monkeypatch per variant: its patches end with it
        built = {"monkeypatch": patch, **shared}
        try:
            function(**_arguments(function, given, built, fixtures, lazy))
        except Exception as error:
            error.add_note(f"in variant {function.__name__} {given or ''}")
            raise
    if "host_client" in fixtures and "host" in fixtures:  # the variant's login went with it
        fixtures["host_client"].force_login(fixtures["host"])
    forget_cached_state()  # per-test state some views keep
    for value in fixtures.values():
        if hasattr(value, "cookies"):  # messages the variant left unread
            value.cookies.pop("messages", None)
    for name in refresh:
        if name in fixtures:
            fixtures[name].refresh_from_db()
            fixtures[name]._state.fields_cache.clear()  # e.g. the schedule template it cached
    for value in [*fixtures.values(), *shared.values()]:
        _reload(value)
    if w is not None:
        for match in (w.m, w.o, w.x):
            match.refresh_from_db()


def run_variants(variants, refresh=("tournament",), lazy=None, **fixtures):
    """Run each variant in turn on one shared world, rolling its writes back after it.

    A variant is a function, or ``(function, {param: value})`` for one case of a parametrized
    test, or a ``Group``. It names the fixtures it needs as parameters (``interview`` is made
    fresh for it). Building the world per test costs more than most variants spend on what they
    check. After each rollback the ``refresh`` fixtures and the calendar world's matches are
    reloaded, since the objects in memory still hold what the variant wrote. ``lazy`` maps a
    name to a function that builds that fixture's rows for the variants asking for it (inside
    their rollback), when only some variants want them.
    """
    lazy = lazy or {}
    for variant in variants:
        if isinstance(variant, Group):
            with undone():
                build = lazy[variant.shared]
                shared = {variant.shared: build(**{p: fixtures[p] for p in _needs(build)})}
                for member in variant.variants:
                    _run_one(member, fixtures, lazy, refresh, shared)
            for name in refresh:
                if name in fixtures:
                    fixtures[name].refresh_from_db()
        else:
            _run_one(variant, fixtures, lazy, refresh, {})


def unplace_payload(match, **extra):
    match.refresh_from_db()
    return {"match": match.pk, "version": match.version, **extra}


def shift_body(w, matches, minutes, **extra):
    rows = []
    for m in matches:
        m.refresh_from_db()
        rows.append({"id": m.pk, "version": m.version})
    return {"matches": rows, "minutes": minutes, **extra}


def resolve(client, match, confirm=None):
    """The match panel's Schedule automatically for ``match`` (at its version in memory)."""
    payload = {"match": match.pk, "version": match.version}
    if confirm is not None:
        payload["confirm"] = confirm
    return post(client, api("calendar_resolve", match.stage.league.tournament), payload)


def set_importance(client, match, choice):
    """The match panel's Important pick list for ``match``, at its current version."""
    match.refresh_from_db()
    payload = {"match": match.pk, "version": match.version, "importance": choice}
    return post(client, api("calendar_importance", match.stage.league.tournament), payload)
