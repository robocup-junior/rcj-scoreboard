"""Shared fixtures: one private tournament with a league and a draft stage, plus a
logged-in client per permission seat. Factories are imported lazily (they touch models)."""

import re

import pytest

# Fails tests whose bulk writes to audited models go unlogged; see the module docstring.
# ci_shard splits the run into CI_SHARD="<index>/<count>" parts for parallel CI jobs.
pytest_plugins = ["tests.audit_guard", "tests.ci_shard", "inspection.tests.fixtures"]


def pytest_configure():
    from django.conf import settings

    # PBKDF2 costs ~0.28 s per make_password; the login views hash on every POST.
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


# The exhaustive route sweeps and the migration tests are about 55% of CI time. CI runs them
# in the non-blocking `sweeps` job (`-m sweep`) instead of the gate (`-m "not sweep"`); a plain
# local `pytest` still runs everything. The sweeps are split over several files, matched by
# prefix (test_access_matrix*.py, test_archive_lock*.py).
_SWEEP_PREFIXES = ("test_archive_lock", "test_access_matrix")
_MIGRATION_FILE = re.compile(r"^test_migration_\d+_.*\.py$|_migration\.py$")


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
def tournament(db):
    from core.tests.factories import TournamentFactory

    return TournamentFactory(is_public=False)


@pytest.fixture
def system_mail_templates(db):
    """Ensure the system MailTemplate rows seeded by migration 0022 exist.

    Data-migration rows are wiped by any ``transaction=True`` test's flush, so later
    tests on the same worker would find none. This calls the migration's own seeding
    function, which is a no-op when system templates already exist.
    """
    import importlib

    from django.apps import apps

    seed = importlib.import_module("core.migrations.0022_seed_system_mail_templates")
    seed.seed_system_mail_templates(apps, None)


@pytest.fixture
def public_tournament(tournament):
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    return tournament


@pytest.fixture
def league(tournament):
    from core.tests.factories import LeagueFactory

    return LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")


@pytest.fixture
def stage(league):
    from core.tests.factories import StageFactory

    return StageFactory(league=league, name="Round 1", stage_type="round_robin")


@pytest.fixture
def host(tournament):
    from tests.helpers import make_caller

    return make_caller("host", tournament)


@pytest.fixture
def scorer(tournament):
    """Sport-wide Rescue judge + Scorekeeper: what an EDITOR became (core/0026)."""
    from tests.helpers import make_caller

    return make_caller("scorer", tournament)


@pytest.fixture
def region_admin(tournament):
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
