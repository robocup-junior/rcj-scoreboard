"""Archive retention for real public-follow and ordinary notification history."""

import datetime as dt
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import OutboundEmail, Team, TeamFollow
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.archive import drop_queued_mail, forget_followers
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    StageFactory,
    TeamFactory,
)
from core.tests.notification_retention_helpers import _request_follow
from core.tests.notification_retention_helpers import world as world
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

# Archive retention: what archiving deletes with the site switch archive_deletes_data on.
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("archive_deletes_data")]


def _notification_history(client, world, email, *, sent, ordinary=""):
    _request_follow(client, world, email, confirm=True)
    if ordinary:
        optins.record_optin(world.tournament, email, source="self")
    if ordinary == "contact":
        world.team.contacts.create(email=email, kind="mentor")
    match = MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        field=FieldFactory(tournament=world.tournament),
        scheduled_start=world.clock.now.replace(hour=14),
    )
    if ordinary == "referee":
        ref = RefereeFactory(
            tournament=world.tournament, person__user=None, person__email=email, active=True
        )
        MatchRefereeFactory(match=match, referee=ref)
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(hours=1)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(minutes=30)
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now = world.clock.now.replace(hour=14, minute=45)
    plan_tournament(world.tournament, world.clock.now)
    rows = list(OutboundEmail.objects.filter(to_email=email, kind__in=["change", "reminder"]))
    assert {r.kind for r in rows} == {"change", "reminder"}
    assert all(email in r.dedupe_key for r in rows)
    if sent:
        assert outbox.drain().sent == len(rows)
    return [r.pk for r in rows]


def _address_locations(delivery, email):
    """Inspect only real retained mail fields; never seed an address into an unrelated field."""
    fields = (
        "to_email",
        "dedupe_key",
        "subject",
        "html_body",
        "plain_body",
        "payload",
        "click_map",
        "reason",
        "events",
    )
    return {
        name: getattr(delivery, name)
        for name in fields
        if email in json.dumps(getattr(delivery, name))
    }


@pytest.mark.parametrize("sent", [False, True])
def test_archive_removes_visitor_address_from_actual_reminder_and_change_rows(client, world, sent):
    email = "visitor@example.test"
    ids = _notification_history(client, world, email, sent=sent)
    before = OutboundEmail.objects.count()

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
    assert OutboundEmail.objects.count() == before
    rows = list(OutboundEmail.objects.filter(pk__in=ids))
    assert all(r.to_email == "" for r in rows)
    assert {r.pk: _address_locations(r, email) for r in rows} == {r.pk: {} for r in rows}
    assert {r.status for r in rows} == {"sent" if sent else "dropped"}


@pytest.mark.parametrize("sent", [False, True])
def test_archive_removes_confirmation_address_after_the_last_followed_team_is_deleted(
    client, world, sent
):
    email = "deleted-team-visitor@example.test"
    delivery = _request_follow(client, world, email, sent=sent)
    assert not world.team.stage_entries.exists()
    client.force_login(make_caller("host", world.tournament))
    url = reverse(
        "tournament:team_delete",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "pk": world.team.pk,
        },
    )
    assert client.post(url).status_code == 302
    assert not Team.objects.filter(pk=world.team.pk).exists()
    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
    delivery.refresh_from_db()
    assert delivery.team_id is None and not delivery.teams.exists()

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

    delivery.refresh_from_db()
    assert _address_locations(delivery, email) == {}
    assert delivery.status == ("sent" if sent else "dropped")


@pytest.mark.parametrize("ordinary", ["optin_only", "contact", "referee"])
def test_archive_keeps_opted_in_address_and_ordinary_notification_history(client, world, ordinary):
    email = f"{ordinary}@example.test"
    _notification_history(client, world, email, sent=True, ordinary=ordinary)
    fields = (
        "to_email",
        "dedupe_key",
        "subject",
        "html_body",
        "plain_body",
        "payload",
        "click_map",
        "status",
    )
    rows = OutboundEmail.objects.filter(tournament=world.tournament).order_by("pk")
    before = list(rows.values_list(*fields))

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
    assert list(rows.values_list(*fields)) == before


# One axis at a time from the baseline (a bare visitor's held notice, dropped by the host): who
# the recipient is, and which action the host took on which stage of the notice.
@pytest.mark.parametrize(
    ("ordinary", "action"),
    [
        ("visitor", "held_dont_send"),
        ("contact", "held_dont_send"),
        ("referee", "held_dont_send"),
        ("visitor", "queued_dont_send"),
        ("visitor", "queued_send_now"),
    ],
)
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

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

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
