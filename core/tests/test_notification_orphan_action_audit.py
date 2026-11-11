"""Renewing a visitor follow must not strand an email address in mail action audits."""

import datetime as dt
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import OutboundEmail, TeamFollow
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.tests.factories import StageFactory, TeamFactory
from core.tests.test_notification_archive_retention import _request_follow
from core.tests.test_notification_archive_retention import world as world
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("ordinary", ["visitor", "active_contact", "inactive_contact"])
def test_reconfirmation_deletes_old_queue_without_stranding_visitor_action_address(
    client, world, ordinary
):
    email = f"{ordinary}@example.test"
    _request_follow(client, world, email, confirm=True)
    ordinary_optin = None
    if ordinary != "visitor":
        world.team.contacts.create(email=email, kind="mentor")
        ordinary_optin, _ = optins.record_optin(world.tournament, email, source="self")
    MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=world.clock.now.replace(hour=14),
    )
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(hours=5, minutes=45)
    plan_tournament(world.tournament, world.clock.now)
    reminder = OutboundEmail.objects.get(to_email=email, kind="reminder", status="queued")
    actor = make_caller("host", world.tournament)
    client.force_login(actor)
    action = reverse("tournament:mail_outgoing_action", kwargs={"slug": world.tournament.slug})
    assert client.post(action, {"row": f"mail-{reminder.pk}", "do": "send_now"}).status_code == 302
    entry = LogEntry.objects.get_for_object(reminder).get()
    before = LogEntry.objects.values().get(pk=entry.pk)
    assert email in before["object_repr"] and before["actor_id"] == actor.pk
    if ordinary == "inactive_contact":
        assert optins.opt_out(ordinary_optin)
    subscription = TeamFollow.objects.get(team=world.team, email=email)
    stop = reverse("core:notify_follow", args=[subscription.token])
    assert client.post(stop).status_code == 200
    follow = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.team.pk,
        },
    )
    assert client.post(follow, {"email": email}).status_code == 302
    confirm = reverse("core:notify_confirm", args=[subscription.token])
    assert client.post(confirm).status_code == 200
    assert OutboundEmail.objects.filter(pk=reminder.pk).exists() == (ordinary == "active_contact")
    # Audit rows deliberately outlive their mail object; archiving must not leave its
    # visitor identity behind even when re-confirmation removed that mail first.
    assert LogEntry.objects.filter(pk=entry.pk).exists()
    archive = reverse("tournament:archive", kwargs={"slug": world.tournament.slug})

    assert client.post(archive, {"archive": "1"}).status_code == 302

    world.tournament.refresh_from_db()
    assert world.tournament.is_archived
    after = LogEntry.objects.values().get(pk=entry.pk)
    if ordinary == "visitor":
        assert email not in json.dumps(after, default=str)
        assert {k: v for k, v in after.items() if k != "object_repr"} == {
            k: v for k, v in before.items() if k != "object_repr"
        }
    else:
        assert after == before
        ordinary_optin.refresh_from_db()
        assert ordinary_optin.active == (ordinary == "active_contact")
    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
