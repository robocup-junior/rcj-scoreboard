"""Root conftest — shared fixtures for the whole test suite.

Fixture surface stays minimal: `authenticated_client` wraps
pytest-django's `client` with `force_login(UserFactory())`. `db` +
`client` are NOT redeclared; pytest-django ships both already.
"""

import pytest


@pytest.fixture
def authenticated_client(client, db):
    # Local import: factory modules pull in app models, which must not
    # run before Django's app registry is ready during conftest import.
    from core.tests.factories import UserFactory

    client.force_login(UserFactory())
    return client
