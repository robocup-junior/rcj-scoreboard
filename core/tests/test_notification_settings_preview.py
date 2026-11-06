"""Saving settings that would make mail due now asks first, naming the mails (P-N10)."""

import datetime as dt
from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.notifications.preview import preview
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from core.tests.test_notifications_planner import raw, set_rule
from soccer.models import Match
from soccer.tests.factories import FieldFactory, MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

FORM = {
    "enabled": "on",
    "reminders_enabled": "on",
    "changes_enabled": "on",
    "batch_minutes": "30",
    "urgent_minutes": "0",
}


@pytest.fixture
def world(client):
    now = timezone.now().replace(microsecond=0)
    today = now.date()
    tournament = TournamentFactory(
        timezone="UTC", start_date=today - dt.timedelta(1), end_date=today + dt.timedelta(1)
    )
    conf = NotificationSettings.objects.create(
        tournament=tournament, enabled=True, batch_minutes=30, urgent_minutes=0
    )
    set_rule(tournament, "match", [15])
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    stage = StageFactory(league=league, status="open")
    home, away = TeamFactory(league=league, name="Home FC"), TeamFactory(league=league, name="Away")
    home.contacts.create(email="h@example.test", kind="mentor")
    optins.record_optin(tournament, "h@example.test", source="host")
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=now + dt.timedelta(hours=2),
        field=FieldFactory(tournament=tournament),
    )
    client.force_login(make_caller("host", tournament))
    client.url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    client.world = SimpleNamespace(now=now, tournament=tournament, conf=conf, match=match)
    return client


def _pending_change(world):
    """A change waiting in the 30-minute batching window, seen 5 minutes ago."""
    w = world.world
    plan_tournament(w.tournament, w.now - dt.timedelta(minutes=10))
    raw(Match.objects.filter(pk=w.match.pk)).update(scheduled_start=w.now + dt.timedelta(hours=3))
    plan_tournament(w.tournament, w.now - dt.timedelta(minutes=5))
    assert not OutboundEmail.objects.filter(kind="change").exists()


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_a_shorter_batching_window_that_makes_a_notice_due_asks_first(world):
    _pending_change(world)
    response = world.post(world.url, {**FORM, "batch_minutes": "3"})
    assert response.status_code == 200
    body = response.content.decode()
    assert 'id="due-now"' in body and "alert-danger" in body
    assert "1 mail will go out now" in body and "Schedule change for" in body
    assert NotificationSettings.objects.get().batch_minutes == 30  # nothing saved, nothing sent
    assert not OutboundEmail.objects.exists()
    confirmed = world.post(world.url, {**FORM, "batch_minutes": "3", "confirm_due": "1"})
    assert confirmed.status_code == 302
    assert NotificationSettings.objects.get().batch_minutes == 3


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_a_stale_confirmation_is_shown_again(world):
    _pending_change(world)
    response = world.post(world.url, {**FORM, "batch_minutes": "3", "confirm_due": "7"})
    assert response.status_code == 200 and b'id="due-now"' in response.content


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_a_save_that_makes_nothing_due_goes_straight_through(world):
    response = world.post(world.url, {**FORM, "batch_minutes": "20"})
    assert response.status_code == 302


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_changing_the_urgent_window_can_make_a_held_notice_due(world):
    _pending_change(world)  # the match moved to 3 hours ahead: not urgent at 0 minutes
    response = world.post(world.url, {**FORM, "urgent_minutes": "240"})
    assert response.status_code == 200 and b'id="due-now"' in response.content


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_enabling_lists_what_will_be_queued_at_all(world):
    raw(NotificationSettings.objects.filter(pk=world.world.conf.pk)).update(enabled=False)
    response = world.post(world.url, FORM)
    body = response.content.decode()
    assert response.status_code == 200 and "Switch on notifications?" in body
    assert 'id="queued-at-all"' in body
    assert "1 reminder will be queued;" in body and "the first leaves" in body


def test_the_preview_compares_with_the_saved_settings(world):
    tournament = world.world.tournament
    _pending_change(world)
    candidate = NotificationSettings.objects.get(pk=world.world.conf.pk)
    assert not preview(tournament, candidate)  # unchanged: the next pass would do the same
    candidate.batch_minutes = 3
    found = preview(tournament, candidate)
    assert len(found.due_now) == 1 and found.subjects[0].startswith("Schedule change")
    assert found.queued_count == 1 and found.first_label


def test_a_preview_of_switched_off_settings_is_empty(world):
    tournament = world.world.tournament
    candidate = NotificationSettings.objects.get(pk=world.world.conf.pk)
    candidate.enabled = False
    found = preview(tournament, candidate)
    assert not found and found.queued_count == 0
