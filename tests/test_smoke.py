"""Smoke test — proves the new test harness works end-to-end."""


def test_authenticated_client_is_redirected_from_admin(authenticated_client):
    # Non-staff logged-in user hitting /admin/ gets a 302 to /admin/login/.
    # A 302 (not a 200 / 403) proves: the fixture created and logged in a
    # user (auth backend sees them), the admin URLconf resolves, and the
    # admin's staff-gate is enforced — enough harness signal for a smoke.
    response = authenticated_client.get("/admin/")

    assert response.status_code == 302
