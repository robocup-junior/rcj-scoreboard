"""Shared fixtures: one private tournament with a league and a draft stage, plus a
logged-in client per permission seat. Factories are imported lazily (they touch models)."""

import re

import pytest

# Fails tests whose bulk writes to audited models go unlogged; see the module docstring.
pytest_plugins = [
    "tests.audit_guard",
    "inspection.tests.fixtures",
    "interviews.tests.fixtures",
    "tests.world",
]


def pytest_configure():
    from django.conf import settings

    # PBKDF2 costs ~0.28 s per make_password; the login views hash on every POST.
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

    # The scoreboard has only English so far. The tests need a second language to choose; its
    # texts stay in English, because nothing is translated into it.
    settings.LANGUAGES = [("en", "English"), ("de", "Deutsch (Du)")]


# The sweep tier is what the nightly `sweeps` workflow (`-m sweep`) runs; `addopts` deselects it
# from the default run (`-m "not sweep"`). It holds three kinds of test:
#   * the exhaustive route sweeps, the link crawls, the glossary scan and the migration tests: slow,
#     and they check routing, permissions, navigation and data migrations rather than features
#     (marked below by file name);
#   * tests whose app lines the default run already covers, moved here to keep the default run
#     short (#798). Each such module, test or parametrized case says so in code: `pytestmark =
#     pytest.mark.sweep`, `@pytest.mark.sweep`, or `pytest.param(..., marks=pytest.mark.sweep)`.
#     Nothing is deleted: every rule still runs every night on main;
#   * exhaustive-by-input variants of a rule the default run checks once.
# A new test goes in the default run; mark it `sweep` only when its lines are covered there
# already. The two route sweeps are split over several files, so files are matched by prefix
# (test_access_matrix*.py, test_archive_lock*.py).
_SWEEP_PREFIXES = (
    "test_archive_lock",
    "test_access_matrix",
    "test_reachability",
    "test_role_link_crawl",
    "test_choosers_are_picklists",
    "test_glossary_words",  # scans every source and renders ~25 pages; wording, not behaviour
)
_MIGRATION_FILE = re.compile(r"^test_migration_(?!audit).*\.py$|_migration\.py$")


@pytest.hookimpl(tryfirst=True)  # mark before `-m` deselects
def pytest_collection_modifyitems(items):
    for item in items:
        name = item.path.name
        cls = item.cls.__name__ if item.cls else ""
        if (
            name.startswith(_SWEEP_PREFIXES)
            or _MIGRATION_FILE.search(name)
            or cls.startswith("TestMigration")
        ):
            item.add_marker(pytest.mark.sweep)


@pytest.fixture(autouse=True)
def _empty_cache():
    """The cache outlives a test, and tests sharing a module world share primary keys."""
    yield
    from tests.facets import forget_cached_state

    forget_cached_state()


@pytest.fixture(autouse=True)
def _mail_sending_on(request, monkeypatch):
    """The outbox sends: a site admin switched sending on in the site settings, as on a live
    site. Tests of the switch itself are marked ``sending_switch`` and read the real setting."""
    if request.node.get_closest_marker("sending_switch") is None:
        monkeypatch.setattr("core.models.SiteSettings.sends_mail", classmethod(lambda cls: True))


@pytest.fixture(autouse=True)
def _scoring_graph_library(request):
    """A test with a database starts with the site library of scoring graphs as it ships, so a
    league added in the test gets its graph from it (nothing seeds the library by itself). A test
    about an empty library deletes the rows."""
    marker = request.node.get_closest_marker("django_db")
    names = set(request.fixturenames)
    if marker is not None and marker.kwargs.get("transaction"):
        request.getfixturevalue("transactional_db")
    elif marker is not None or "db" in names:
        request.getfixturevalue("db")
    elif "transactional_db" in names:
        request.getfixturevalue("transactional_db")
    else:
        return
    from tests.world import seed_scoring_graph_library

    # In the module's open transaction the library is already there, and a test's deletion of it
    # is rolled back with the test.
    if "_module_atomic" in names and request.getfixturevalue("_module_atomic"):
        return
    seed_scoring_graph_library()


@pytest.fixture
def user(db):
    from core.tests.factories import UserFactory

    return UserFactory()


@pytest.fixture
def admin_user(db):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_superuser(
        email="admin@example.test", password="testpass"
    )


@pytest.fixture
def admin_client(client, admin_user):
    client.force_login(admin_user)
    return client


@pytest.fixture
def archive_deletes_data(db):
    """Archiving deletes personal data: a site admin switched it on in the site settings."""
    from core.models import SiteSettings

    SiteSettings(archive_deletes_data=True).save()


@pytest.fixture
def tournament(_shared_copy):
    if _shared_copy is not None:
        return _shared_copy["tournament"]
    from core.tests.factories import TournamentFactory

    return TournamentFactory(is_public=False)


@pytest.fixture
def system_mail_templates(db):
    """Ensure the system MailTemplate rows seeded by migration core 0003 exist.

    Data-migration rows are wiped by any ``transaction=True`` test's flush, so later
    tests on the same worker would find none. This calls the migration's own seeding
    function, which is a no-op when system templates already exist.
    """
    import importlib

    from django.apps import apps

    from tests.audit_guard import unlogged_writes

    seed = importlib.import_module("core.migrations.0003_system_mail_templates_and_log_indexes")
    with unlogged_writes("system templates are seeded by migration 0003, which logs no entries"):
        seed.seed_system_mail_templates(apps, None)


@pytest.fixture
def public_tournament(tournament):
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    return tournament


@pytest.fixture
def league(tournament, _shared_copy):
    if _shared_copy is not None and "league" in _shared_copy:
        return _shared_copy["league"]
    from core.tests.factories import LeagueFactory

    return LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")


@pytest.fixture
def stage(league, _shared_copy):
    if _shared_copy is not None and "stage" in _shared_copy:
        return _shared_copy["stage"]
    from core.tests.factories import StageFactory

    return StageFactory(league=league, name="Round 1", stage_type="round_robin")


@pytest.fixture
def host(tournament, _shared_copy):
    if _shared_copy is not None and "host" in _shared_copy:
        return _shared_copy["host"]
    from tests.helpers import make_caller

    return make_caller("host", tournament)


@pytest.fixture
def scorer(tournament, _shared_copy):
    """The results desk: sport-wide Rescue judge + Soccer committee."""
    if _shared_copy is not None and "scorer" in _shared_copy:
        return _shared_copy["scorer"]
    from tests.helpers import make_caller

    return make_caller("scorer", tournament)


@pytest.fixture
def region_admin(tournament, _shared_copy):
    if _shared_copy is not None and "region_admin" in _shared_copy:
        return _shared_copy["region_admin"]
    from tests.helpers import make_caller

    return make_caller("region_admin", tournament)


@pytest.fixture
def host_client(client, host):
    client.force_login(host)
    return client


@pytest.fixture
def scorer_client(client, scorer):
    client.force_login(scorer)
    return client


@pytest.fixture
def viewer_client(client, user):
    """Logged in, but no membership anywhere."""
    client.force_login(user)
    return client


@pytest.fixture
def region_admin_client(client, region_admin):
    client.force_login(region_admin)
    return client


@pytest.fixture
def client_for(client, tournament):
    """``client_for("host")`` -> a fresh client logged in as that role on ``tournament``.

    Roles are ``tests.helpers.CALLER_KINDS``; ``anon`` stays logged out.
    """
    from django.test import Client

    from tests.helpers import make_caller

    def make(role):
        new_client = Client()
        if role != "anon":
            new_client.force_login(make_caller(role, tournament))
        return new_client

    return make


@pytest.fixture
def schedule_viewer_for(monkeypatch):
    """``schedule_viewer_for(tournament)`` -> a client signed in with a test-only soccer role
    that reads the internal schedule (``schedule.view``) and edits nothing. No built-in role
    holds exactly that (a referee holds no permission set, the committee holds everything), so
    the read-only paths of the schedule pages are exercised through a role added to ``ROLES``
    for the test."""
    from django.test import Client

    from core.roles import ROLES, Cap, Role, Sport
    from core.tests.factories import UserFactory
    from tests.helpers import give_permission

    role = Role(
        "soccer.test_viewer",
        Sport.SOCCER,
        "Schedule viewer",
        "Test only: reads the internal schedule, changes nothing.",
        frozenset({Cap.SCHEDULE_VIEW, Cap.TEAMS_AFFILIATION_VIEW}),
    )
    monkeypatch.setitem(ROLES, role.key, role)

    def make(tournament):
        user = UserFactory()
        give_permission(user, tournament, role.key)
        client = Client()
        client.force_login(user)
        return client

    return make


@pytest.fixture
def loop_screens(monkeypatch):
    """The bundled judge screen templates are the ones with a stretch loop, an evacuation zone group
    beside it and the Maze tile group (:data:`LOOP_SCREENS`): what the designer and the flows can
    do, which the shipped templates do not all use."""
    from rescue.rules import library
    from rescue.tests.judge_designer_helpers import LOOP_SCREENS

    monkeypatch.setattr(library, "BUNDLED_TEMPLATES", LOOP_SCREENS)
