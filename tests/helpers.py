"""Assertions shared by view tests."""

ANON_REDIRECT = "login"


def assert_access(client_for, url, *, method="get", data=None, **expected):
    """Assert the status each role gets for ``url``.

    ``expected`` maps role -> status code, or ``"login"`` for a redirect to
    the login page. Roles come from the ``client_for`` fixture.
    """
    for role, want in expected.items():
        response = getattr(client_for(role), method)(url, data or {})
        if want == ANON_REDIRECT:
            assert response.status_code == 302, (role, response.status_code)
            assert "/accounts/login/" in response["Location"], role
        else:
            assert response.status_code == want, (role, response.status_code, want)
