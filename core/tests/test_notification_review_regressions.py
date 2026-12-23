"""Functional regressions for notification review findings, with passing controls."""

from types import SimpleNamespace

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    ReminderRule,
    TeamFollow,
)
from core.notifications import outbox
from core.notifications.passes import run_pass
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory, TeamFactory
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

BASE_URL = "https://scoreboard.example.test"


@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_waiting_reminders_match_the_schedule_after_the_next_pass(schedule):
    """A missing base URL leaves real queued reminders for a later ordinary pass; each match
    gets one change (or none) while its reminder waits."""
    tournament, match = schedule.tournament, schedule.match
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    match.away_team.name = "Opp unchanged"
    match.away_team.save(update_fields=["name"])
    matches = {"unchanged": match}
    for change in ("cancelled", "start", "field"):
        matches[change] = MatchFactory(
            stage=match.stage,
            home_team=match.home_team,
            away_team=TeamFactory(league=match.home_team.league, name=f"Opp {change}"),
            scheduled_start=at(14),
            field=match.field,
        )
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 45))
    reminders = {
        c: next(
            r
            for r in OutboundEmail.objects.filter(kind="reminder")
            if f"Opp {c}" in str(r.payload["lines"])
        )
        for c in matches
    }
    for reminder in reminders.values():
        assert reminder.item_key and reminder.payload["expires_at"] == at(14).isoformat()
    with override_settings(PUBLIC_BASE_URL=""):
        blocked = outbox.drain(at(13, 45))
    assert blocked.blocked == "no PUBLIC_BASE_URL"
    assert set(OutboundEmail.objects.values_list("status", flat=True)) == {"queued"}
    assert not mail.outbox

    matches["cancelled"].status = "cancelled"
    matches["cancelled"].save(update_fields=["status"])
    matches["start"].scheduled_start = at(15)
    matches["start"].save(update_fields=["scheduled_start"])
    matches["field"].field = FieldFactory(tournament=tournament, name="Table 9")
    matches["field"].save(update_fields=["field"])

    result = run_pass(at(13, 46))

    assert not result.error
    for change, field, value in (
        ("cancelled", "status", "cancelled"),
        ("start", "start", at(15).isoformat()),
        ("field", "field", "Table 9"),
    ):
        reminder = reminders[change]
        assert NotifiedItemState.objects.get(item_key=reminder.item_key).current_fp[field] == value
    for change, reminder in reminders.items():
        reminder.refresh_from_db()
        messages = [
            m for m in mail.outbox if m.subject == reminder.subject and f"Opp {change}" in m.body
        ]
        expected = "sent" if change in ("unchanged", "field") else "dropped"
        assert reminder.status == expected, (change, reminder.payload["lines"])
        if expected == "sent":
            assert len(messages) == 1, change
            assert ("Table 3" in messages[0].body) is (change == "unchanged"), change
            assert ("Table 9" in messages[0].body) is (change == "field"), change
        else:
            assert not messages, change


@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_an_expired_waiting_reminder_is_dropped_by_the_next_pass(schedule):
    tournament = schedule.tournament
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 45))
    reminder = OutboundEmail.objects.get(kind="reminder")
    with override_settings(PUBLIC_BASE_URL=""):
        outbox.drain(at(13, 45))
    assert not run_pass(at(14, 1)).error
    reminder.refresh_from_db()
    assert reminder.status == "dropped" and not mail.outbox


@pytest.mark.parametrize("saved_settings", [False, True], ids=["first-save", "existing-row"])
@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_enabling_previews_the_reminder_that_the_saved_settings_make_due(
    schedule, client, monkeypatch, saved_settings
):
    """The first save and an existing disabled row must have the same confirmation."""
    from core.notifications import preview as previews

    tournament = schedule.tournament
    if saved_settings:
        NotificationSettings.objects.create(tournament=tournament, enabled=False)
    assert ReminderRule.objects.filter(tournament=tournament).exists() == saved_settings
    client.force_login(make_caller("host", tournament))
    # Keep the auth/session clock real; only this preview's clock is fixed.
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 50)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {"enabled": "on", "reminders_enabled": "on", "batch_minutes": "10"}
    first = client.post(url, form)
    assert first.status_code == 200
    assert first.context["counts"]["addresses"] == 1
    advertised = len(first.context["ahead"].due_now)
    assert first.context["ahead"].queued_count == 1
    assert first.context["ahead"].first_when == at(13, 55)
    assert ReminderRule.objects.filter(tournament=tournament).exists() == saved_settings
    assert not NotificationSettings.objects.filter(tournament=tournament, enabled=True).exists()

    # A welcome-only confirmation must not authorize the newly due reminder.
    second = client.post(url, {**form, "confirm_enable": "1"})
    welcome_only_status = second.status_code
    if second.status_code == 200:
        assert len(second.context["ahead"].due_now) == 1
        final = client.post(url, {**form, "confirm_enable": "1", "confirm_due": "1"})
        assert final.status_code == 302
    else:
        assert second.status_code == 302
    assert NotificationSettings.objects.get(tournament=tournament).enabled
    plan_tournament(tournament, at(13, 50))
    assert OutboundEmail.objects.filter(tournament=tournament, kind="reminder").count() == 1
    assert advertised == 1, (
        f"preview advertised {advertised} reminders; post-save planner queued one; "
        f"welcome-only confirmation returned {welcome_only_status}"
    )
    assert b'id="due-now"' in first.content
    assert b"No reminder will be queued" not in first.content
    assert welcome_only_status == 200


@pytest.mark.parametrize("switch", ["follows_and_reminders", "all_notifications"])
@override_settings(PUBLIC_BASE_URL=BASE_URL)
def test_enabling_follow_mail_previews_the_candidate_audience(
    schedule, client, monkeypatch, switch
):
    """Enabling follows must preview just as enabling reminders for existing follows does."""
    from core.notifications import preview as previews

    tournament = schedule.tournament
    # This regression is about a retained public follow, with no contact reminder due.
    contact = NotificationOptIn.objects.get(tournament=tournament)
    contact.reminders = False
    contact.save(update_fields=["reminders"])
    NotificationSettings.objects.create(
        tournament=tournament,
        enabled=switch != "all_notifications",
        public_follow_enabled=switch != "follows_and_reminders",
        reminders_enabled=switch != "follows_and_reminders",
    )
    TeamFollow.objects.create(
        tournament=tournament,
        team=schedule.match.home_team,
        email="visitor@example.test",
        confirmed_at=at(8),
    )
    client.force_login(make_caller("host", tournament))
    monkeypatch.setattr(previews, "timezone", SimpleNamespace(now=lambda: at(13, 48)))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {
        "enabled": "on",
        "reminders_enabled": "on",
        "changes_enabled": "on",
        "public_follow_enabled": "on",
        "batch_minutes": "10",
    }
    first = client.post(url, form)
    assert first.status_code in (200, 302)
    advertised = len(first.context["ahead"].due_now) if first.status_code == 200 else 0
    if switch == "all_notifications":
        assert first.context["counts"]["addresses"] == 2
        assert first.context["counts"]["followers"] == 1
        assert first.context["counts"]["welcomes"] == 1
    if first.status_code == 200:
        final = client.post(url, {**form, "confirm_due": "1", "confirm_enable": "2"})
        assert final.status_code == 302
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert conf.public_follow_enabled and conf.reminders_enabled
    plan_tournament(tournament, at(13, 48))
    assert (
        OutboundEmail.objects.filter(
            tournament=tournament, to_email="visitor@example.test", kind="reminder"
        ).count()
        == 1
    )
    assert first.status_code == 200, (
        f"settings saved without due-now confirmation (HTTP {first.status_code}); "
        "next planner pass queued one visitor reminder"
    )
    assert advertised == 1
    assert b'id="due-now"' in first.content
