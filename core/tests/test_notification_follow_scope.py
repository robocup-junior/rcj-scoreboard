"""Follow lifecycle regressions using the real public and planner paths."""

import pytest
from django.core import mail
from django.urls import reverse

from core.models import OutboundEmail
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.tests.factories import TeamFactory
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, confirm, fixture_match, two_follows
from core.tests.notification_follow_helpers import world as world

pytestmark = pytest.mark.django_db


def test_an_unrelated_follow_does_not_authorize_a_stopped_teams_queued_reminder(client, world):
    first, second, reminder = two_follows(client, world)
    assert client.post(reverse("core:notify_follow", args=[second.token])).status_code == 200
    OutboundEmail.objects.filter(kind="follow_confirm").delete()

    result = outbox.drain(at(13, 51))

    reminder.refresh_from_db()
    first.refresh_from_db()
    assert first.active
    assert result.sent == 0 and result.dropped == 1 and reminder.status == "dropped"


@pytest.mark.parametrize("role", ["follow", "contact"])
@pytest.mark.parametrize("remove_first", [False, True])
def test_a_queued_change_batch_keeps_only_its_current_team_scopes(
    client, world, role, remove_first
):
    second_team = TeamFactory(league=world.league)
    if role == "follow":
        first_follow = confirm(client, world, world.team)
        confirm(client, world, second_team)
    else:
        first_contact = world.team.contacts.create(email="v@example.test", kind="mentor")
        second_team.contacts.create(email="v@example.test", kind="mentor")
        optins.record_optin(world.tournament, "v@example.test", source="self")
    first_match = fixture_match(world, world.team, 16)
    second_match = fixture_match(world, second_team, 17)
    plan_tournament(world.tournament, at(8))
    for match, hour in ((first_match, 18), (second_match, 19)):
        match.scheduled_start = at(hour)
        match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, at(9))
    plan_tournament(world.tournament, at(9, 11))
    delivery = OutboundEmail.objects.get(kind="change")
    if remove_first:
        if role == "follow":
            assert (
                client.post(reverse("core:notify_follow", args=[first_follow.token])).status_code
                == 200
            )
        else:
            first_contact.delete()
    OutboundEmail.objects.filter(kind="follow_confirm").delete()

    result = outbox.drain(at(9, 12))

    delivery.refresh_from_db()
    assert result.sent == 1 and delivery.status == "sent"
    body = mail.outbox[0].body
    assert "17:00" in body and "19:00" in body
    assert ("16:00" in body) is not remove_first
    assert ("18:00" in body) is not remove_first
    assert len(delivery.payload["lines"]) == (1 if remove_first else 2)
