"""Root conftest — shared fixtures for the whole test suite.

Lives at the repo root so pytest's conftest chaining makes these
fixtures visible to `tests/`, `core/tests/`, `soccer/tests/`,
`public/tests/` at once. App-local specialisations can arrive later in
`<app>/tests/conftest.py` — pytest will layer them on top of these.

Fixtures shipped in v1:

- `user` — a freshly-built `UserFactory()` instance.
- `authenticated_client` — pytest-django's `client` pre-authenticated
  via `force_login`. Bypasses the auth pipeline, which is the right
  default for view-permission tests; reserve a real-login fixture for
  the issue that first tests the login flow itself.

`client` + `db` are NOT redeclared — pytest-django already ships both.
Redeclaring them would only serve to shadow the library and confuse
anyone reading from the fixture backwards.
"""

import pytest


@pytest.fixture
def user(db):
    # Local import keeps test-only code out of the Django startup path
    # when pytest collects conftest before the app registry is ready.
    from core.tests.factories import UserFactory

    return UserFactory()


@pytest.fixture
def authenticated_client(client, user):
    client.force_login(user)
    return client
