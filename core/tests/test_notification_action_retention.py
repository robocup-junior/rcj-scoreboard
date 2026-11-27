"""Archive removes visitor addresses from real notification action audit entries."""

import datetime as dt
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import OutboundEmail
from core.notifications import optin as optins
from core.notifications.archive import purge_for_archive
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory, StageFactory, TeamFactory
from core.tests.test_notification_archive_retention import _request_follow
from core.tests.test_notification_archive_retention import world as world
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("ordinary", ["visitor", "contact", "referee"])
@pytest.mark.parametrize("action", ["held_dont_send", "queued_dont_send", "queued_send_now"])
def test_archive_preserves_action_trail_without_retaining_visitor_address(
    client, world, ordinary, action
):
    email = f"{ordinary}@example.test"
    _request_follow(client, world, email, confirm=True)
    if ordinary != "visitor":
        optins.record_optin(world.tournament, email, source="self")
    if ordinary == "contact":
        world.team.contacts.create(email=email, kind="mentor")
    match = MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=world.clock.now.replace(hour=14),
        field=FieldFactory(tournament=world.tournament),
    )
    if ordinary == "referee":
        referee = RefereeFactory(
            tournament=world.tournament, person__email=email, person__user=None, active=True
        )
        MatchRefereeFactory(match=match, referee=referee)
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(hours=1)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, world.clock.now)
    if action == "held_dont_send":
        key, do = f"held-{email}", "dont_send"
    else:
        world.clock.now += dt.timedelta(minutes=11)
        plan_tournament(world.tournament, world.clock.now)
        queued = OutboundEmail.objects.get(to_email=email, kind="change")
        key = f"mail-{queued.pk}"
        do = "dont_send" if action == "queued_dont_send" else "send_now"
    actor = make_caller("host", world.tournament)
    client.force_login(actor)
    url = reverse("tournament:mail_outgoing_action", kwargs={"slug": world.tournament.slug})

    response = client.post(url, {"row": key, "do": do})

    assert response.status_code == 302
    delivery = OutboundEmail.objects.get(to_email=email, kind="change")
    entries = LogEntry.objects.get_for_object(delivery)
    before = list(entries.order_by("pk").values())
    assert len(before) == 1 and before[0]["actor_id"] == actor.pk
    assert email in before[0]["object_repr"]
    if action == "held_dont_send":
        assert before[0]["changes"]["to_email"] == ["None", email]

    purge_for_archive(world.tournament)

    delivery.refresh_from_db()
    after = list(entries.order_by("pk").values())
    assert len(after) == len(before)
    if ordinary == "visitor":
        assert delivery.to_email == ""
        assert email not in json.dumps(after, default=str)
        trail = (
            "id",
            "action",
            "actor_id",
            "actor_email",
            "timestamp",
            "object_pk",
            "additional_data",
        )
        assert [{key: row[key] for key in trail} for row in after] == [
            {key: row[key] for key in trail} for row in before
        ]
        assert [
            {key: value for key, value in row["changes"].items() if key != "to_email"}
            for row in after
        ] == [
            {key: value for key, value in row["changes"].items() if key != "to_email"}
            for row in before
        ]
    else:
        assert delivery.to_email == email and after == before
