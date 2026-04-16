"""Smoke test — proves the new test harness works end-to-end.

Exercises in one run: pytest-django DB setup, --reuse-db, factory-boy
via UserFactory, the shared `user` + `authenticated_client` fixtures,
and pytest-env's env-var injection (implicit: if it hadn't run, the
production-safety tripwires in settings.py would have aborted pytest
at import time, not failed this test).
"""


def test_authenticated_client_can_load_admin(authenticated_client, user):
    # Escalate in-test rather than via a dedicated StaffUserFactory —
    # keeps factory surface minimal until a real test demands the split.
    user.is_staff = True
    user.save(update_fields=["is_staff"])

    response = authenticated_client.get("/admin/")

    assert response.status_code == 200
