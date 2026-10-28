"""Shared fixtures: one private tournament with a league and a draft stage, plus a
logged-in client per permission seat. Factories are imported lazily (they touch models)."""

import pytest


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


@pytest.fixture
def django_admin_on():
    """``/admin/`` mounted, as with ``DJANGO_ADMIN_ENABLED=1`` (off by default unless DEBUG)."""
    from tests.helpers import django_admin

    with django_admin(True):
        yield


@pytest.fixture
def django_admin_off():
    """``/admin/`` unmounted, as in production."""
    from tests.helpers import django_admin

    with django_admin(False):
        yield
