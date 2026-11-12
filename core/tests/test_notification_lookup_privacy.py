"""Notification consent details follow the viewer's current recipient scope."""

import pytest

from core.notifications import optin as optins
from core.tests.factories import UserFactory
from core.tests.test_notifications_log import login
from core.tests.test_notifications_log import world as world

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["host", "soccer.committee", "rescue.committee"])
@pytest.mark.parametrize("active", [False, True])
def test_lookup_consent_details_stay_inside_the_committees_scope(client, world, role, active):
    recorder = UserFactory(email="rescue-consent-recorder@example.test")
    note = "Recorded on the Rescue registration sheet"
    optin, _ = optins.record_optin(
        world.tournament,
        "r@example.test",
        source="host",
        recorded_by=recorder,
        note=note,
        reminders=False,
        changes=True,
    )
    if not active:
        optins.opt_out(optin)
    login(client, role, world)

    response = client.get(world.lookup, {"email": "r@example.test"})

    assert response.status_code == 200
    html = response.content.decode()
    if role == "soccer.committee":
        assert response.context["optin"] is None
        assert note not in html and recorder.email not in html
        assert "They opted out" not in html and "They have not opted in" not in html
        assert "Wants:" not in html
    else:
        assert response.context["optin"].pk == optin.pk
        assert note in html and recorder.email in html
        assert "Wants:" in html


def test_lookup_hides_current_consent_after_role_removal_but_keeps_authorized_history(
    client, world
):
    optins.record_optin(
        world.tournament, "s@example.test", source="host", note="Private updated consent"
    )
    world.soccer.contacts.all().delete()
    login(client, "soccer.committee", world)

    response = client.get(world.lookup, {"email": "s@example.test"})

    assert response.status_code == 200
    assert response.context["optin"] is None
    assert "Private updated consent" not in response.content.decode()
    assert [mail.subject for mail in response.context["deliveries"]] == [f"for {world.soccer.name}"]
