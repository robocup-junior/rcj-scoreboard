"""Root conftest — shared fixtures for the whole test suite.

`db` + `client` are NOT redeclared; pytest-django ships both already.
"""

import pytest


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
