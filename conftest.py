"""Root conftest — shared fixtures for the whole test suite.

`db` + `client` are NOT redeclared; pytest-django ships both already.
"""

from typing import NamedTuple

import pytest


class Member(NamedTuple):
    """A tournament member plus a test client already logged in as them."""

    user: object
    client: object


@pytest.fixture
def host_client_for(db):
    """Factory: bind a fresh user to a tournament and log them in.

    Returns a callable ``(tournament, *, role="host") -> Member`` so a test
    can grab a scoped, authenticated client in one line::

        client = host_client_for(tournament).client

    ``role`` accepts any ``TournamentMembership.Role`` value (e.g.
    ``"editor"``). Each call creates its own ``Client``, so one test can
    hold several members at once.
    """

    def _make(tournament, *, role="host"):
        # Local import: factory modules pull in app models, which must not
        # run before Django's app registry is ready during conftest import.
        from django.test import Client

        from core.tests.factories import TournamentMembershipFactory, UserFactory

        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=tournament, role=role)
        client = Client()
        client.force_login(user)
        return Member(user=user, client=client)

    return _make


@pytest.fixture
def user(db):
    # Local import: factory modules pull in app models, which must not
    # run before Django's app registry is ready during conftest import.
    from core.tests.factories import UserFactory

    return UserFactory()


@pytest.fixture
def authenticated_client(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def admin_user(db):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_superuser(email="admin@example.test", password="testpass")


@pytest.fixture
def admin_client(client, admin_user):
    client.force_login(admin_user)
    return client
