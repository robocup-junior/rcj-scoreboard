"""Shared fixtures. ``db`` and ``client`` come from pytest-django.

The tournament fixtures build one private tournament with a league and a
draft round-robin stage; role fixtures give a logged-in client for each
seat in the permission matrix (host / editor / viewer / region admin /
superuser). Factories are imported lazily because they touch app models.
"""

import pytest


@pytest.fixture
def user(db):
    from core.tests.factories import UserFactory

    return UserFactory()


@pytest.fixture
def authenticated_client(client, user):
    client.force_login(user)
    return client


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


def _member(tournament, role):
    from core.tests.factories import TournamentMembershipFactory, UserFactory

    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    return user


@pytest.fixture
def host(tournament):
    return _member(tournament, "host")


@pytest.fixture
def editor(tournament):
    return _member(tournament, "editor")


@pytest.fixture
def region_admin(tournament):
    from core.tests.factories import RegionAdminFactory

    return RegionAdminFactory(region=tournament.region).user


@pytest.fixture
def host_client(client, host):
    client.force_login(host)
    return client


@pytest.fixture
def editor_client(client, editor):
    client.force_login(editor)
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

    Roles: ``anon``, ``viewer`` (authenticated non-member), ``editor``, ``host``,
    ``region_admin``, ``superuser``.
    """
    from django.test import Client

    from core.tests.factories import RegionAdminFactory, UserFactory

    def make(role):
        c = Client()
        if role == "anon":
            return c
        if role in ("host", "editor"):
            c.force_login(_member(tournament, role))
        elif role == "viewer":
            c.force_login(UserFactory())
        elif role == "region_admin":
            c.force_login(RegionAdminFactory(region=tournament.region).user)
        elif role == "superuser":
            c.force_login(UserFactory(is_superuser=True, is_staff=True))
        else:
            raise ValueError(role)
        return c

    return make
