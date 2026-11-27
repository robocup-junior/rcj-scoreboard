"""Archive retention for real public-follow and ordinary notification history."""

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail, Team, TeamFollow
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.archive import purge_for_archive
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from core.tests.test_notifications_planner import set_rule
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch, settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://archive.example.test"
    clock = SimpleNamespace(now=dt.datetime(2030, 3, 14, 8, tzinfo=dt.UTC))
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    tournament = TournamentFactory(
        timezone="UTC", start_date=clock.now.date(), end_date=dt.date(2030, 3, 16), is_public=True
    )
    NotificationSettings.objects.create(
        tournament=tournament, enabled=True, public_follow_enabled=True
    )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    set_rule(tournament, "match", [15])
    return SimpleNamespace(clock=clock, tournament=tournament, league=league, team=team)


def _request_follow(client, world, email, *, sent=True, confirm=False):
    url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.team.pk,
        },
    )
    assert client.post(url, {"email": email}).status_code == 302
    subscription = TeamFollow.objects.get(team=world.team, email=email)
    confirmation = OutboundEmail.objects.get(to_email=email, kind="follow_confirm")
    if sent:
        assert outbox.drain().sent == 1
    if confirm:
        assert (
            client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code
            == 200
        )
    return confirmation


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

    purge_for_archive(world.tournament)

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

    purge_for_archive(world.tournament)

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

    purge_for_archive(world.tournament)

    assert not TeamFollow.objects.filter(tournament=world.tournament).exists()
    assert list(rows.values_list(*fields)) == before
