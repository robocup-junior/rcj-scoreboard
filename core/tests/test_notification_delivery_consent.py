"""Queued schedule mail must use current consent and audience membership."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core import reminders
from core.models import NotificationOptIn, NotificationSettings, OutboundEmail, ReminderRule
from core.notifications import audience as audience_module
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


def _at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def _mail_settings(settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"


def _world(monkeypatch, role="contact"):
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    conf = NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=0)
    for category in (reminders.MATCH, reminders.SHIFT):
        ReminderRule.objects.update_or_create(
            tournament=tournament,
            category=category,
            discipline="",
            league=None,
            team=None,
            item_key="",
            defaults={"reminders": reminders.as_entries([30]), "minimum": []},
        )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    match = MatchFactory(
        stage=StageFactory(league=league, status="open"),
        home_team=team,
        away_team=TeamFactory(league=league),
        field=FieldFactory(tournament=tournament),
        scheduled_start=_at(14),
    )
    email = "person@example.test"
    membership = []
    if role == "contact":
        member = team.contacts.create(email=email, kind="mentor")
    elif role == "referee":
        member = RefereeFactory(tournament=tournament, person__email=email, active=True)
        MatchRefereeFactory(match=match, referee=member)
    else:
        member = team
        membership.append((email, ("team", team.pk)))
        monkeypatch.setattr(
            audience_module,
            "AUDIENCE_SOURCES",
            [
                *audience_module.AUDIENCE_SOURCES,
                lambda t: membership if t.pk == tournament.pk else [],
            ],
        )
    optin = optins.record_optin(tournament, email, source="self")[0]
    return SimpleNamespace(
        tournament=tournament,
        conf=conf,
        team=team,
        match=match,
        email=email,
        optin=optin,
        member=member,
        membership=membership,
    )


def _queue(world, kind="reminder"):
    plan_tournament(world.tournament, _at(8))
    if kind == "change":
        world.match.scheduled_start = _at(15)
        world.match.save(update_fields=["scheduled_start"])
        now = _at(9)
    else:
        now = _at(13, 30)
    plan_tournament(world.tournament, now)
    delivery = OutboundEmail.objects.get(
        tournament=world.tournament, to_email=world.email, kind=kind
    )
    assert delivery.types == [kind] and delivery.status == "queued"
    return delivery, now


@pytest.mark.parametrize("kind", ["reminder", "change"])
@pytest.mark.parametrize("disabled_by", ["recipient", "tournament"])
def test_queued_type_obeys_preferences_changed_before_delivery(
    client, monkeypatch, kind, disabled_by
):
    world = _world(monkeypatch)
    delivery, now = _queue(world, kind)
    if disabled_by == "recipient":
        remaining = "changes" if kind == "reminder" else "reminders"
        response = client.post(
            reverse("core:notify_manage", args=[world.optin.manage_token]), {remaining: "on"}
        )
        assert response.status_code == 200
        world.optin.refresh_from_db()
        assert world.optin.active and getattr(world.optin, remaining)
    else:
        field = "reminders_enabled" if kind == "reminder" else "changes_enabled"
        setattr(world.conf, field, False)
        world.conf.save(update_fields=[field])

    result = outbox.drain(now)

    delivery.refresh_from_db()
    assert result.dropped == 1 and delivery.status == "dropped"
    assert not mail.outbox


@pytest.mark.parametrize("role", ["contact", "referee", "extra"])
@pytest.mark.parametrize("remove", [False, True])
def test_queued_mail_requires_a_current_role(monkeypatch, role, remove):
    world = _world(monkeypatch, role)
    delivery, now = _queue(world)
    if remove:
        if role == "contact":
            world.member.delete()
        elif role == "referee":
            world.member.active = False
            world.member.save(update_fields=["active"])
        else:
            world.membership.clear()
    assert (world.email in audience_module.audience(world.tournament)) is not remove
    assert NotificationOptIn.objects.get(pk=world.optin.pk).active

    result = outbox.drain(now)

    delivery.refresh_from_db()
    assert delivery.status == ("dropped" if remove else "sent")
    assert result.dropped == int(remove) and result.sent == int(not remove)
    assert [message.to for message in mail.outbox] == ([] if remove else [[world.email]])


def test_recreated_contact_keeps_consent_and_receives_queued_mail(monkeypatch):
    world = _world(monkeypatch)
    delivery, now = _queue(world)
    before = NotificationOptIn.objects.values().get(pk=world.optin.pk)
    world.member.delete()
    world.team.contacts.create(email=world.email.upper(), kind="mentor")
    assert world.email in audience_module.audience(world.tournament)

    result = outbox.drain(now)

    delivery.refresh_from_db()
    assert result.sent == 1 and delivery.status == "sent"
    assert mail.outbox[0].to == [world.email]
    assert NotificationOptIn.objects.values().get(pk=world.optin.pk) == before
