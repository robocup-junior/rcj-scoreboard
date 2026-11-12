"""The notification lookup must use the actual referee delivery address."""

import pytest

from core.notifications import optin as optins
from core.tests.test_notifications_log import login
from core.tests.test_notifications_log import world as world

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("active", "account_email", "reachable"),
    [(True, None, True), (False, "ref@example.test", False), (True, "other@example.test", False)],
)
def test_lookup_uses_the_referees_current_delivery_address(
    client, world, active, account_email, reachable
):
    from core.notifications.audience import audience
    from core.tests.factories import UserFactory
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(
        tournament=world.tournament,
        active=active,
        login_email="ref@example.test",
        user=UserFactory(email=account_email) if account_email else None,
    )
    optins.record_optin(world.tournament, "ref@example.test", source="self")
    assert ("ref@example.test" in audience(world.tournament)) is reachable
    login(client, "host", world)

    response = client.get(world.lookup, {"email": "ref@example.test"})

    assert response.status_code == 200
    assert bool(response.context["referees"]) is reachable
    assert bool(response.context["reasons"]) is not reachable
    if reachable:
        assert referee in response.context["referees"]
