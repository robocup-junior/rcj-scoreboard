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


def _plan_the_history(world, match):
    """The change notice and the reminder for a match that moves one hour later."""
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(hours=1)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, world.clock.now)


def _follower_with_history(client, world, specs):
    """Every address follows the team (``specs``: email -> ordinary kind) and one match is planned."""
    for email, ordinary in specs.items():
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
    for email, ordinary in specs.items():
        if ordinary == "referee":
            ref = RefereeFactory(
                tournament=world.tournament, person__user=None, person__email=email, active=True
            )
            MatchRefereeFactory(match=match, referee=ref)
    return match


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


def test_archive_clears_visitor_addresses_from_real_rows_and_keeps_ordinary_history(client, world):
    """One planned world for sent and unsent visitor rows and for each ordinary recipient kind
    (slow: a full follow, plan and send per address)."""
    visitors = ("unsent@example.test", "sent@example.test")
    ordinary = {
        "optin_only@example.test": "optin_only",
        "contact@example.test": "contact",
        "referee@example.test": "referee",
    }
    match = _follower_with_history(client, world, {**dict.fromkeys(visitors, ""), **ordinary})
    _plan_the_history(world, match)
    world.clock.now += dt.timedelta(minutes=30)
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now = world.clock.now.replace(hour=14, minute=45)
    plan_tournament(world.tournament, world.clock.now)
    rows = {
        email: list(OutboundEmail.objects.filter(to_email=email, kind__in=["change", "reminder"]))
        for email in (*visitors, *ordinary)
    }
    for email, address_rows in rows.items():
        assert {r.kind for r in address_rows} == {"change", "reminder"}, email
        assert all(email in r.dedupe_key for r in address_rows), email
    # The unsent visitor's mail waits for tomorrow; everything else goes out.
    OutboundEmail.objects.filter(to_email="unsent@example.test").update(
        send_after=world.clock.now + dt.timedelta(days=1)
    )
    assert outbox.drain().sent == sum(len(r) for e, r in rows.items() if e != visitors[0])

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
    kept = OutboundEmail.objects.filter(to_email__in=ordinary).order_by("pk")
    before = list(kept.values_list(*fields))
    count = OutboundEmail.objects.count()

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
    assert OutboundEmail.objects.count() == count
    assert list(kept.values_list(*fields)) == before, "ordinary history keeps its address"
    for email, status in (("unsent@example.test", "dropped"), ("sent@example.test", "sent")):
        for row in OutboundEmail.objects.filter(pk__in=[r.pk for r in rows[email]]):
            assert row.to_email == "" and _address_locations(row, email) == {}, email
            assert row.status == status, email


def _host_posts(client, actor, world, row, do):
    client.force_login(actor)
    url = reverse("tournament:mail_outgoing_action", kwargs={"slug": world.tournament.slug})
    assert client.post(url, {"row": row, "do": do}).status_code == 302


def test_archive_preserves_the_action_trail_without_retaining_the_visitor_address(client, world):
    """A held notice dropped by the host, then queued ones dropped or sent now; the recipient is a
    bare visitor, a contact or a referee (slow: one planned world for all five)."""
    held = {
        "visitor_held@example.test": "visitor",
        "contact_held@example.test": "contact",
        "referee_held@example.test": "referee",
    }
    queued = {
        "visitor_qdont@example.test": ("visitor", "dont_send"),
        "visitor_qsend@example.test": ("visitor", "send_now"),
    }
    specs = {**held, **{email: kind for email, (kind, _do) in queued.items()}}
    actor = make_caller("host", world.tournament)
    match = _follower_with_history(
        client, world, {e: "" if k == "visitor" else k for e, k in specs.items()}
    )
    _plan_the_history(world, match)
    for email in held:
        _host_posts(client, actor, world, f"held-{email}", "dont_send")
    world.clock.now += dt.timedelta(minutes=11)
    plan_tournament(world.tournament, world.clock.now)
    for email, (_kind, do) in queued.items():
        pk = OutboundEmail.objects.get(to_email=email, kind="change").pk
        _host_posts(client, actor, world, f"mail-{pk}", do)

    deliveries = {e: OutboundEmail.objects.get(to_email=e, kind="change") for e in specs}
    entries = {e: LogEntry.objects.get_for_object(d) for e, d in deliveries.items()}
    before = {e: list(q.order_by("pk").values()) for e, q in entries.items()}
    for email, rows in before.items():
        assert len(rows) == 1 and rows[0]["actor_id"] == actor.pk, email
        assert email in rows[0]["object_repr"], email
    for email in held:
        assert before[email][0]["changes"]["to_email"] == ["None", email]

    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)

    trail = ("id", "action", "actor_id", "actor_email", "timestamp", "object_pk", "additional_data")
    for email, kind in specs.items():
        delivery = deliveries[email]
        delivery.refresh_from_db()
        after = list(entries[email].order_by("pk").values())
        assert len(after) == len(before[email]), email
        if kind == "visitor":
            assert delivery.to_email == "", email
            assert email not in json.dumps(after, default=str), email
            assert [{key: row[key] for key in trail} for row in after] == [
                {key: row[key] for key in trail} for row in before[email]
            ]
            assert [
                {k: v for k, v in row["changes"].items() if k != "to_email"} for row in after
            ] == [
                {k: v for k, v in row["changes"].items() if k != "to_email"}
                for row in before[email]
            ]
        else:
            assert delivery.to_email == email and after == before[email], email


def test_reconfirmation_and_a_deleted_team_leave_no_visitor_address_behind(client, world):
    """Three recipient kinds re-confirm a follow after a host action, then the last followed team
    goes (slow: one planned world, then an archive)."""
    emails = {
        "visitor": "visitor@example.test",
        "active_contact": "active_contact@example.test",
        "inactive_contact": "inactive_contact@example.test",
    }
    for email in emails.values():
        _request_follow(client, world, email, confirm=True)
    optins_by_kind = {}
    for kind in ("active_contact", "inactive_contact"):
        world.team.contacts.create(email=emails[kind], kind="mentor")
        optins_by_kind[kind], _ = optins.record_optin(world.tournament, emails[kind], source="self")
    match = MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=world.clock.now.replace(hour=14),
    )
    plan_tournament(world.tournament, world.clock.now)
    world.clock.now += dt.timedelta(hours=5, minutes=45)
    plan_tournament(world.tournament, world.clock.now)
    actor = make_caller("host", world.tournament)
    before = {}
    for kind, email in emails.items():
        reminder = OutboundEmail.objects.get(to_email=email, kind="reminder", status="queued")
        _host_posts(client, actor, world, f"mail-{reminder.pk}", "send_now")
        entry = LogEntry.objects.get_for_object(reminder).get()
        before[kind] = LogEntry.objects.values().get(pk=entry.pk)
        assert email in before[kind]["object_repr"] and before[kind]["actor_id"] == actor.pk
        if kind == "inactive_contact":
            assert optins.opt_out(optins_by_kind[kind])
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
        assert OutboundEmail.objects.filter(pk=reminder.pk).exists() == (kind == "active_contact")

    # The last followed team is deleted: its confirmation mails keep no address.
    match.delete()
    outbox.drain()  # the confirmation mails the re-follows queued
    gone = {
        "deleted-team-sent@example.test": _request_follow(
            client, world, "deleted-team-sent@example.test", sent=True
        ),
        "deleted-team-unsent@example.test": _request_follow(
            client, world, "deleted-team-unsent@example.test", sent=False
        ),
    }
    assert not world.team.stage_entries.exists()
    client.force_login(actor)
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
    for delivery in gone.values():
        delivery.refresh_from_db()
        assert delivery.team_id is None and not delivery.teams.exists()

    # Audit rows deliberately outlive their mail object; archiving must not leave its
    # visitor identity behind even when re-confirmation removed that mail first.
    archive = reverse("tournament:archive", kwargs={"slug": world.tournament.slug})

    assert client.post(archive, {"archive": "1"}).status_code == 302

    world.tournament.refresh_from_db()
    assert world.tournament.is_archived
    for kind, email in emails.items():
        after = LogEntry.objects.values().get(pk=before[kind]["id"])
        if kind == "visitor":
            assert email not in json.dumps(after, default=str)
            assert {k: v for k, v in after.items() if k != "object_repr"} == {
                k: v for k, v in before[kind].items() if k != "object_repr"
            }
        else:
            assert after == before[kind]
            optins_by_kind[kind].refresh_from_db()
            assert optins_by_kind[kind].active == (kind == "active_contact")
    for email, delivery in gone.items():
        delivery.refresh_from_db()
        assert _address_locations(delivery, email) == {}
        assert delivery.status == ("sent" if "-sent@" in email else "dropped")
