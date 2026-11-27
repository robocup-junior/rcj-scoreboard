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
        person__email="ref@example.test",
        person__user=UserFactory(email=account_email) if account_email else None,
    )
    optins.record_optin(world.tournament, "ref@example.test", source="self")
    # A disabled referee's person is still an approved volunteer, so their account's address may
    # reach them as one: only the referee seat is checked here.
    reach = audience(world.tournament).get("ref@example.test")
    assert (reach is not None and referee.pk in reach.referee_ids) is reachable
    login(client, "host", world)

    response = client.get(world.lookup, {"email": "ref@example.test"})

    assert response.status_code == 200
    assert bool(response.context["referees"]) is reachable
    if account_email == "other@example.test":
        assert response.context["reasons"]
    if reachable:
        assert referee in response.context["referees"]
