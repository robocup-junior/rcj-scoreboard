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


@pytest.fixture
def admin_user(db):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_superuser(email="admin@example.test", password="testpass")


@pytest.fixture
def admin_client(client, admin_user):
    client.force_login(admin_user)
    return client
