"""Smoke test — proves the new test harness works end-to-end."""


def test_authenticated_client_carries_a_logged_in_user(authenticated_client):
    # Assert authentication on the request itself, not the status code:
    # /admin/ returns 302 for BOTH anonymous and non-staff-logged-in
    # requests, so a status-only assertion would pass even if the
    # fixture silently stopped logging anyone in. Checking
    # `wsgi_request.user.is_authenticated` proves UserFactory created
    # a row, force_login set session auth, and auth middleware read it
    # back on the next request.
    response = authenticated_client.get("/admin/")

    assert response.wsgi_request.user.is_authenticated
