"""Follow lifecycle regressions using the real public and planner paths."""

import pytest
from django.urls import reverse

from core.models import OutboundEmail
from core.notifications.planner import plan_tournament
from core.notifications.render import render_delivery
from core.tests.factories import TeamFactory
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, confirm, fixture_match, two_follows
from core.tests.notification_follow_helpers import world as world

pytestmark = pytest.mark.django_db


def test_a_second_teams_reminder_stops_that_follow(client, world):
    first, second, reminder = two_follows(client, world)

    assert client.post(reminder.payload["manage_path"]).status_code == 200

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.active and not second.active


@pytest.mark.parametrize("both_teams", [False, True])
@pytest.mark.parametrize("removed", [False, True])
def test_batched_follow_changes_offer_stops_for_the_teams_in_the_message(
    client, world, both_teams, removed
):
    first = confirm(client, world, world.team)
    second_team = TeamFactory(league=world.league, name="Second club")
    second = confirm(client, world, second_team)
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    changed = [second_match, first_match] if both_teams else [second_match]
    for match in changed:
        if removed:
            match.delete()
        else:
            match.scheduled_start = at(18)
            match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(9))
    plan_tournament(world.tournament, at(9, 11))
    delivery = OutboundEmail.objects.get(kind="change")

    rendered = render_delivery(delivery)

    second_stop = reverse("core:notify_follow", args=[second.token])
    first_stop = reverse("core:notify_follow", args=[first.token])
    assert second_stop in rendered.plain and second_stop in rendered.html
    assert (first_stop in rendered.plain) is both_teams
    assert (first_stop in rendered.html) is both_teams
    primary = rendered.headers["List-Unsubscribe"]
    assert second_stop in primary or (both_teams and first_stop in primary)
    assert "Stop following Second club" in rendered.plain
    assert ("No longer on your schedule" in rendered.plain) is removed
