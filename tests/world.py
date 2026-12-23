"""A test module's shared world: built once per module, handed to each test as a copy.

Building a tournament with its seeded rows and audit entries costs more than most tests
spend on what they check, so a module that needs the same starting rows builds them once, in
a transaction that stays open for the module and is rolled back after it (the way Django's
``setUpTestData`` does it). Each test then runs in its own savepoint on top of that, so
nothing a test writes outlives it, and gets a deep copy of the built objects, so nothing it
changes in memory leaks into the next test either.

Two ways in:

* the root fixtures ``tournament``, ``league``, ``stage``, ``host``... (``conftest.py``) share
  their rows for every module that uses them, through ``shared_rows``;
* a module with a world of its own writes ``world = module_world(build)``; ``build()`` takes
  no arguments and returns the objects (a dict, a tuple, a model instance...), and ``world``
  is a fixture giving each test its own copy of them.

A module with a ``transaction=True`` test builds nothing up front: a flush cannot run inside
the module's transaction, so its tests build their rows themselves, as they always did.
"""

import copy
import inspect
import sys

import pytest
from django.db import connection, transaction


def _transactional(item) -> bool:
    marker = item.get_closest_marker("django_db")
    if marker is not None and (
        marker.kwargs.get("transaction") or marker.kwargs.get("reset_sequences")
    ):
        return True
    return bool(
        {"transactional_db", "django_db_reset_sequences", "live_server"} & set(item.fixturenames)
    )


def _module_items(request):
    """The collected tests of ``request``'s module (grouped once per session: the list holds them all)."""
    session = request.session
    by_module = session.__dict__.get("_ft_by_module")
    if by_module is None:
        by_module = {}
        for item in session.items:
            by_module.setdefault(getattr(item, "module", None), []).append(item)
        session._ft_by_module = by_module
    return by_module.get(request.module, [])


def seed_scoring_graph_library():
    """The site library of scoring graphs as it ships, so a league added in a test gets its graph
    from it (nothing seeds the library by itself). A test about an empty library deletes the rows."""
    from documents.graphs import bundled
    from documents.models import ScoringGraph

    # The shipped graphs, and one per sport for a league that has no catalog league (the factories').
    sports = [
        {
            "name": f"{sport.title()} ranking",
            "league_kind": sport,
            "year": 2026,
            "notes": "",
            "definition": bundled.default_definition(sport),
        }
        for sport in ("soccer", "rescue")
    ]
    # (``documents.0002`` loads the bundled graphs into a database it creates; a flush removes them.)
    have = set(ScoringGraph.objects.filter(tournament__isnull=True).values_list("name", flat=True))
    ScoringGraph.objects.bulk_create(
        ScoringGraph(
            name=e["name"],
            league_kind=e["league_kind"],
            year=e["year"],
            notes=e["notes"],
            definition=e["definition"],
        )
        for e in [*bundled.LIBRARY, *sports]
        if e["name"] not in have
    )


@pytest.fixture(scope="module")
def _module_atomic(request, django_db_setup, django_db_blocker):
    """Whether the module's tests run inside one open transaction (see the module docstring)."""
    # A test already inside its own savepoint (a fixture asked for by name at run time) cannot
    # start the module's transaction: whatever it built would go with that test's rollback.
    if connection.in_atomic_block or any(_transactional(i) for i in _module_items(request)):
        yield False
        return
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        seed_scoring_graph_library()
    try:
        yield True
    finally:
        with django_db_blocker.unblock():
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


def module_world(build):
    """``world = module_world(build)``: a fixture that gives each test a copy of what ``build()``
    made once for the module. ``build`` runs when the module's first test starts, inside the
    module's transaction; a module that cannot share one (it has ``transaction=True`` tests)
    runs it for every test instead."""
    hidden = f"_built_{build.__name__}"

    def built(**kw):
        if not kw["_module_atomic"] or connection.savepoint_ids:
            return None
        with kw["django_db_blocker"].unblock():
            return build()

    built.__signature__ = inspect.Signature(
        [
            inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for name in ("_module_atomic", "django_db_blocker")
        ]
    )

    def world(**kw):
        value = kw[hidden]
        return build() if value is None else copy.deepcopy(value)

    world.__signature__ = inspect.Signature(
        [
            inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for name in (hidden, "db")
        ]
    )
    # pytest finds a fixture by the name it has in the test module.
    sys._getframe(1).f_globals[hidden] = pytest.fixture(scope="module", name=hidden)(built)
    return pytest.fixture(world)


# The root fixtures (conftest.py) a module shares, in the order they build on each other.
_SHARED = ("tournament", "league", "stage", "host", "scorer", "region_admin")


def _root_names_shared(request) -> set[str]:
    """The ``_SHARED`` fixtures every test of the module that uses the root ``tournament`` gets
    through the root ``conftest.py`` (a module that defines its own ``tournament`` builds that
    one, not this). A row only some tests ask for stays per test: the others must not see it."""
    shared = None
    for item in _module_items(request):
        defs = item._fixtureinfo.name2fixturedefs
        got = {n for n in _SHARED if n in defs and defs[n][-1].baseid == ""}
        if "tournament" in got:
            shared = got if shared is None else shared & got
    return shared or set()


@pytest.fixture(scope="module")
def _shared_rows(request, _module_atomic, django_db_blocker):
    """The root fixtures' rows, built once for the module (``None``: build them per test)."""
    if connection.savepoint_ids or not _module_atomic or not (used := _root_names_shared(request)):
        return None
    from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
    from tests.helpers import make_caller

    rows = {}
    with django_db_blocker.unblock():
        rows["tournament"] = tournament = TournamentFactory(is_public=False)
        if used & {"league", "stage"}:
            rows["league"] = league = LeagueFactory(
                tournament=tournament, abbrev="IR", name="Infrared"
            )
        if "stage" in used:
            rows["stage"] = StageFactory(league=league, name="Round 1", stage_type="round_robin")
        for kind in ("host", "scorer", "region_admin"):
            if kind in used:
                rows[kind] = make_caller(kind, tournament)
    return rows


@pytest.fixture
def _shared_copy(_shared_rows, db):
    """The module's shared rows as this test's own objects (one copy, so a league's
    ``tournament`` is the test's ``tournament``), or ``None`` when the module shares none."""
    return None if _shared_rows is None else copy.deepcopy(_shared_rows)
