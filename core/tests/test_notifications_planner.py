"""Reminders and change notices (#184, PR 3). The planner takes ``now`` as an argument."""

import datetime as dt
import re
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications import optin as optins
from core.notifications.message import change_part, fmt_when, has_news
from core.notifications.passes import plan_due
from core.notifications.render import render_delivery
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from core.tests.notification_planner_helpers import at, change_world, deliveries, move, plan, raw
from core.tests.notification_planner_helpers import world as world
from soccer.models import Match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller, queue_due

pytestmark = pytest.mark.django_db


def test_mail_times_keys_and_a_login_only_referee():
    from django.utils import timezone

    from core.mail.models import fit_key
    from soccer.publish.notices import referee_items

    bratislava = ZoneInfo("Europe/Bratislava")
    summer = dt.datetime(2026, 7, 4, 8, 0, tzinfo=dt.UTC)
    assert fmt_when("2026-03-14T13:20:00+00:00", bratislava) == "Sat 14 Mar 14:20 CET"
    assert fmt_when(summer, bratislava) == "Sat 4 Jul 10:00 CEST"

    assert fit_key("rem:1:a@b.test:x:y") == "rem:1:a@b.test:x:y"
    long = "rem:1:" + "a" * 254 + ":k"
    fitted = fit_key(long)
    assert len(fitted) <= 255 and fitted == fit_key(long) and fitted != fit_key(long + "x")

    referee = RefereeFactory(person__email="ref@example.test", person__user=None)
    stage = StageFactory(league=LeagueFactory(tournament=referee.tournament), status="open")
    MatchRefereeFactory(
        referee=referee, match=MatchFactory(stage=stage, scheduled_start=timezone.now())
    )
    assert [i.scope for i in referee_items(referee.tournament)] == [("referee", referee.pk)]


@pytest.mark.sweep
def test_reminders_go_out_once_at_start_minus_lead_never_after_the_start_and_follow_a_move(
    world, settings
):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    world.home.contacts.create(email="member@example.test", kind="member")
    kwargs = {"stage": world.stage, "home_team": world.home, "away_team": world.away}
    MatchFactory(**kwargs, scheduled_start=at(16), field=world.field)
    MatchFactory(**kwargs, scheduled_start=at(18), field=world.field)
    plan(world, at(8))
    assert not deliveries(), "a first-time recipient is baselined silently"
    assert NotifiedItemState.objects.filter(email="h@example.test").exists()
    plan(world, at(13, 29))
    assert not deliveries()
    plan(world, at(13, 30))
    reminder = deliveries("reminder").get()
    assert reminder.to_email == "h@example.test" and "Away FC" in reminder.lines[0]
    assert reminder.payload["expires_at"] == at(14).isoformat()
    assert list(reminder.teams.all()) == [world.home]
    assert reminder.team == world.home and reminder.team_name == world.home.name
    assert reminder.sport == world.home.league.league_type
    plan(world, at(13, 31))
    plan(world, at(13, 31))
    assert deliveries("reminder").count() == 1
    # Simulate a racing planner that read the state before the first one committed.
    NotifiedItemState.objects.update(reminded_for=None)
    plan(world, at(13, 31))
    assert deliveries("reminder").count() == 1, "planning twice queues one reminder"
    assert set(deliveries().values_list("to_email", flat=True)) == {"h@example.test"}

    # A moved match gets a new reminder for the new start, with the change merged in.
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(15, 0))
    plan(world, at(14, 40))  # inside the new lead window
    second = deliveries("reminder").order_by("id")[1]
    assert "15:00" in second.subject
    assert any("Time: " in line and "→" in line for line in second.lines)
    html = render_delivery(second).html
    assert "Changed since your last notice: " in html and "Time: <s " in html
    assert re.search(r"15:00 [A-Z]+</strong>", html)  # the new time, with its zone
    assert not deliveries("change")

    plan(world, at(16, 5))  # started with no reminder sent: none now
    assert deliveries("reminder").count() == 2
    plan(world, at(17, 55))  # the notifier was down until five minutes before the start
    assert deliveries("reminder").count() == 3
    plan(world, at(18, 1))  # started: nothing new
    assert deliveries("reminder").count() == 3


@pytest.mark.sweep
def test_nothing_is_planned_or_sent_while_a_switch_is_off(world):
    assert plan(world, at(8), dry_run=True) and not NotifiedItemState.objects.exists()
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(enabled=False)
    assert queue_due(at(13, 40)) == 0
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(enabled=True)
    assert queue_due(at(13, 40, day=10)) == 0  # outside the dates
    world.tournament.is_archived = True
    world.tournament.save()
    assert queue_due(at(13, 40)) == 0
    world.tournament.is_archived = False
    world.tournament.save()
    assert not deliveries()

    ghost = TeamFactory(league=world.league, name="Ghost FC")
    MatchFactory(
        stage=world.stage,
        home_team=world.home,
        away_team=ghost,
        scheduled_start=at(14, 10),
        field=world.field,
        visibility="internal",
    )
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(reminders_enabled=False)
    plan(world, at(8))
    plan(world, at(13, 40))
    assert not deliveries(), "reminders can be switched off"
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(reminders_enabled=True)
    plan(world, at(13, 41))
    reminder = deliveries().get()
    assert "Ghost FC" not in str(reminder.payload), "internal matches never send"


def test_changes_batch_into_one_notice_per_window_and_name_what_changed(world):
    def changes():
        return deliveries("change")

    change_world(world)
    # three changes in the window make one message with the final state
    move(world, 15)
    plan(world, at(9, 0))
    move(world, 16)
    plan(world, at(9, 4))
    move(world, 17)
    plan(world, at(9, 9))
    assert not changes()
    plan(world, at(9, 10))
    change = changes().get()
    assert len(change.lines) == 1
    assert "17:00" in change.lines[0] and "14:00" in change.lines[0]
    plan(world, at(9, 30))
    assert changes().count() == 1

    move(world, 18)
    plan(world, at(10, 0))
    move(world, 17)
    plan(world, at(10, 5))
    plan(world, at(10, 30))
    assert changes().count() == 1, "a change and its revert send nothing"

    other = FieldFactory(tournament=world.tournament, name="Table 9")
    raw(Match.objects.filter(pk=world.match.pk)).update(field=other)
    plan(world, at(11, 0))
    plan(world, at(11, 10))
    assert changes().count() == 2
    line = changes().order_by("id").last().lines[0]
    assert "Table 3" in line and "Table 9" in line, "a field change is named"

    raw(Match.objects.filter(pk=world.match.pk)).update(
        away_team=None, away_placeholder="Winner of A"
    )
    plan(world, at(12, 0))
    plan(world, at(12, 10))
    raw(Match.objects.filter(pk=world.match.pk)).update(away_team=world.away, away_placeholder="")
    plan(world, at(13, 0))
    plan(world, at(13, 10))
    assert changes().count() == 4
    line = changes().order_by("id").last().lines[0]
    assert "→ Away FC" in line.split("Opponent: ")[1], "a placeholder filled in says so"

    kept = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(20), field=world.field
    )
    Match.objects.filter(pk=world.match.pk).delete()
    plan(world, at(14, 0))
    plan(world, at(14, 10))
    lines = changes().order_by("id").last().lines
    assert changes().count() == 5
    assert any(line.startswith("New:") for line in lines)
    assert any(line.startswith("No longer on your schedule") for line in lines)

    extra = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(16), field=world.field
    )
    plan(world, at(14, 30))
    extra.delete()
    plan(world, at(14, 35))
    plan(world, at(14, 50))
    assert changes().count() == 5, "an item added and removed inside the window sends nothing"

    raw(Match.objects.filter(pk=kept.pk)).update(status="cancelled")
    plan(world, at(15, 0))
    plan(world, at(15, 10))
    assert changes().count() == 6
    assert changes().order_by("id").last().lines[0].startswith("Cancelled")
    plan(world, at(19, 40))
    assert not deliveries("reminder"), "a cancelled match gets no reminder"

    late = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(21), field=world.field
    )
    plan(world, at(15, 20))
    raw(Match.objects.filter(pk=late.pk)).update(scheduled_start=at(9, 0), status="completed")
    plan(world, at(15, 30))
    plan(world, at(15, 45))
    assert changes().count() == 6, "a change to a started or reported match gives nothing"


def set_short_notice(world, minutes):
    """The one tournament-wide short-notice number (Scheduling settings)."""
    template = world.tournament.schedule_template
    template.rest_threshold_minutes = minutes  # the one "Minimum rest before match" setting
    template.save(update_fields=["rest_threshold_minutes"])


@pytest.mark.sweep
def test_late_changes_wait_for_the_window_unless_they_are_urgent(world):
    from core.notifications.planner import is_urgent

    set_short_notice(world, 45)
    assert is_urgent(at(14, 44), at(14), world.conf)
    assert not is_urgent(at(14, 46), at(14), world.conf)
    assert not is_urgent(None, at(14), world.conf)

    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(10, 0, day=1))
    plan(world, at(20))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(11, 0, day=1))
    plan(world, at(23, 0))
    assert not deliveries("change")
    plan(world, at(23, 9))
    assert not deliveries("change")
    plan(world, at(23, 10))
    assert deliveries("change").count() == 1, "sends at the end of the batching window"

    # The one "Minimum rest before match" setting is also the urgent window (an hour here).
    set_short_notice(world, 60)
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 55))
    plan(world, at(23, 15))
    assert deliveries("change").count() == 2, "an urgent change goes out before the window ends"

    set_short_notice(world, 15)
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 59))
    plan(world, at(23, 16))
    plan(world, at(23, 20))
    assert deliveries("change").count() == 2  # 43 minutes ahead is not urgent now
    set_short_notice(world, 45)
    plan(world, at(23, 21))
    assert deliveries("change").count() == 3  # now within the window: urgent


def test_a_move_back_to_a_start_already_reminded_about_is_still_told(world):
    plan(world, at(8))
    plan(world, at(13, 31))  # reminded of 14:00
    move(world, 14, 5)
    plan(world, at(13, 36))
    assert deliveries("reminder").count() == 2 and not deliveries("change")
    move(world, 14)
    plan(world, at(13, 40))
    plan(world, at(13, 41))
    assert deliveries("reminder").count() == 2
    (line,) = deliveries("change").get().lines
    assert re.search(r"Time: .*14:05 UTC → .*14:00 UTC", line)


def test_a_match_delayed_after_its_start_is_a_change_of_the_time_people_know(world):
    set_short_notice(world, 0)
    plan(world, at(8))
    plan(world, at(13, 31))
    other = FieldFactory(tournament=world.tournament, name="Table 9")
    raw(Match.objects.filter(pk=world.match.pk)).update(field=other)
    plan(world, at(13, 55))  # collected until 14:05, when the match has started
    plan(world, at(14, 6))
    assert not deliveries("change"), "a started item gives nothing"
    move(world, 15)
    plan(world, at(14, 7))
    plan(world, at(14, 17))
    (line,) = deliveries("change").get().lines
    assert re.search(r"Time: .*14:00 UTC → .*15:00 UTC", line)
    assert "Field: Table 3 → Table 9" in line


@pytest.mark.parametrize(
    ("item_key", "old", "new", "expected"),
    [
        (
            "soccer.match:1:2",
            {"status": "cancelled"},
            {"status": "scheduled", "field": "Table 3"},
            "Back on: Item, Thu 14 Mar 14:00 UTC, Table 3.",
        ),
        ("soccer.assign:1:2", {"home": "A"}, {"home": "B"}, "Home: A → B"),
        ("soccer.assign:1:2", {"away": "A"}, {"away": "B"}, "Away: A → B"),
        ("event:1", {"name": "Talk"}, {"name": "Final talk"}, "Name: Talk → Final talk"),
        (
            "rescue.run:1",
            {"team": "A", "_scope": ["team", 1]},
            {"team": "B", "_scope": ["team", 2]},
            "Team: A → B",
        ),
        ("rescue.run:1", {"team": "A"}, {"team": "B"}, None),  # only renamed
        ("rescue.run:1", {"status": "pending"}, {"status": "running"}, None),
        ("event:1", {"_scope": ["team", 1]}, {"_scope": ["referee", 2]}, None),
    ],
)
def test_a_changed_fact_is_named_in_the_notice_or_is_no_change(item_key, old, new, expected):
    start = {"start": at(14).isoformat()}
    state = NotifiedItemState(
        item_key=item_key, title="Item", notified_fp={**start, **old}, current_fp={**start, **new}
    )
    assert has_news(state, dt.UTC) is (expected is not None)
    if expected is not None:
        assert change_part(state, dt.UTC)["line"].splitlines()[-1] == expected


@pytest.mark.parametrize(
    ("tracking", "queue_age_minutes"), [("click", 90)]
)  # an open counts the same
@override_settings(NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR=1)
def test_tracked_change_mail_still_reserves_the_recipient_cap(
    world, client, monkeypatch, tracking, queue_age_minutes
):
    from django.urls import reverse

    from core.notifications import outbox

    change_world(world)
    move(world, 15)
    plan(world, at(9))
    plan(world, at(9, 10))
    first = deliveries("change").get()
    OutboundEmail.objects.filter(pk=first.pk).update(
        created_at=at(9, 10) - dt.timedelta(minutes=queue_age_minutes)
    )
    monkeypatch.setattr("django.utils.timezone.now", lambda: at(9, 10))
    with override_settings(PUBLIC_BASE_URL="https://scoreboard.example.test"):
        assert outbox.drain(at(9, 10)).sent == 1
    first.refresh_from_db()
    if tracking == "open":
        response = client.get(reverse("core:mail_open", args=[first.tracking_token]))
        assert response.status_code == 200
    else:
        key = next(iter(first.click_map))
        response = client.get(reverse("core:mail_click", args=[first.tracking_token, key]))
        assert response.status_code == 302
    first.refresh_from_db()
    assert first.status == ("opened" if tracking == "open" else "clicked")

    move(world, 16)
    plan(world, at(9, 20))
    plan(world, at(9, 31))

    assert deliveries("change").count() == 1
    assert NotifiedItemState.objects.get(email="h@example.test").pending_since is not None
    plan(world, at(10, 11))
    assert deliveries("change").count() == 2


@pytest.mark.sweep
def test_notices_follow_the_audience_of_referees_and_teams(world):
    ref_user = make_caller("viewer", world.tournament)
    referee = RefereeFactory(
        tournament=world.tournament,
        person__first_name="Rex",
        person__last_name="Whistle",
        person__user=ref_user,
    )
    optins.record_optin(world.tournament, ref_user.email, source="host")
    world.home.contacts.create(email="other-contact@example.test", kind="member")
    plan(world, at(8))
    move(world, 15)
    assignment = MatchRefereeFactory(match=world.match, referee=referee)
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    change = deliveries("change").get(to_email=ref_user.email)
    assert change.for_referee and change.lines[0].startswith("New: Refereeing")
    assert "Table 3" in change.lines[0]
    assignment.delete()
    plan(world, at(10, 0))
    plan(world, at(10, 10))
    assert deliveries("change").filter(to_email=ref_user.email).count() == 2
    plan(world, at(14, 40))
    mails = deliveries().filter(to_email="h@example.test")
    assert mails.exists()
    for d in mails:
        blob = str(d.payload) + d.subject
        assert "Whistle" not in blob and "other-contact" not in blob
        assert "token" not in blob.lower(), "team messages never carry names, contacts or tokens"


@pytest.mark.sweep
def test_a_person_who_opts_out_or_switches_off_changes_stops_getting_those_mails(world):
    plan(world, at(8))
    raw(NotificationOptIn.objects.all()).update(changes=False)
    move(world, 15)
    plan(world, at(9, 0))
    plan(world, at(9, 30))
    assert not deliveries("change")
    state = NotifiedItemState.objects.get(email="h@example.test")
    assert state.pending_since is None and state.notified_fp == state.current_fp
    plan(world, at(14, 40))
    reminder = deliveries("reminder").get()
    assert reminder.types == ["reminder"]
    assert not any("Changed since your last notice" in line for line in reminder.lines)

    optins.opt_out(NotificationOptIn.objects.get())
    move(world, 16)
    sent = deliveries().count()
    plan(world, at(15, 40))
    assert deliveries().count() == sent
    optins.record_optin(world.tournament, "h@example.test", source="self")
    world.home.contacts.all().delete()
    sent = deliveries().count()  # opting in again dropped what was queued
    plan(world, at(15, 41))
    assert deliveries().count() == sent, "a removed contact is not mailed"


@pytest.mark.sweep
def test_opting_in_again_baselines_and_a_tournament_without_changes_merges_none(world):
    plan(world, at(8))
    optins.opt_out(NotificationOptIn.objects.get())
    plan(world, at(9))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(15, 0))
    optins.record_optin(world.tournament, "h@example.test", source="self")
    plan(world, at(9, 30))
    assert not deliveries("change")
    assert not deliveries()
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(16, 0))
    plan(world, at(9, 40))
    plan(world, at(9, 50))  # the batch window (10 minutes) has passed
    assert deliveries("change").count() == 1

    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(changes_enabled=False)
    move(world, 17)
    plan(world, at(16, 40))
    reminder = deliveries("reminder").get()
    assert reminder.types == ["reminder"]
    assert not any("Changed since your last notice" in line for line in reminder.lines)
    assert NotifiedItemState.objects.get(email="h@example.test").pending_since is None


@pytest.mark.parametrize("fixed", [False, True])
def test_a_reminder_due_long_before_the_tournament_goes_out_on_time(world, fixed):
    """A match with a reminder 14 days before it, or at a fixed time earlier still."""
    from core.models import ReminderRule

    due = at(14) - dt.timedelta(days=30 if fixed else 14)
    entry = {"at": due.isoformat()} if fixed else {"before": 14 * 24 * 60}
    ReminderRule.objects.create(
        tournament=world.tournament,
        item_key=f"soccer.match:{world.match.pk}",
        reminders=[entry],
    )
    assert queue_due(due - dt.timedelta(minutes=1)) == 0
    assert queue_due(due) == 1


def test_change_notices_and_enrolling_start_one_day_before_the_tournament(world):
    """An earlier pass sends reminders and nothing else; a person it reminded is told on the
    first day of the change notices what is different from that reminder."""
    from core.models import ReminderRule

    set_short_notice(world, 0)
    world.conf.email_unactivated_referees = True
    world.conf.save(update_fields=["email_unactivated_referees"])
    RefereeFactory(tournament=world.tournament, person__email="r@example.test", person__user=None)
    ReminderRule.objects.create(
        tournament=world.tournament,
        item_key=f"soccer.match:{world.match.pk}",
        reminders=[{"before": 10 * 24 * 60}],
    )
    other = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(18), field=world.field
    )
    early = at(14, day=-10)
    assert queue_due(early) == 1 and deliveries("reminder").count() == 1

    raw(Match.objects.filter(pk=other.pk)).update(scheduled_start=at(19))
    raw(Match.objects.filter(pk=world.match.pk)).update(
        field=FieldFactory(tournament=world.tournament, name="Table 9")
    )
    MatchFactory(stage=world.stage, home_team=world.home, scheduled_start=at(20))
    assert queue_due(early + dt.timedelta(hours=1)) == 0
    assert queue_due(at(23, 59, day=-2)) == 0
    assert not NotificationOptIn.objects.filter(email="r@example.test").exists()

    queue_due(at(0, day=-1))
    assert NotificationOptIn.objects.filter(email="r@example.test").exists()
    queue_due(at(0, 10, day=-1))
    (line,) = deliveries("change").get().lines
    assert line.endswith("Field: Table 3 → Table 9")


def test_an_item_cancelled_before_anyone_was_told_is_no_news_until_it_is_back_on(world):
    plan(world, at(8))
    match = MatchFactory(
        stage=world.stage,
        home_team=world.home,
        scheduled_start=at(18),
        field=world.field,
        status="cancelled",
    )
    plan(world, at(9))
    plan(world, at(9, 11))
    assert not deliveries("change")
    raw(Match.objects.filter(pk=match.pk)).update(status="scheduled")
    plan(world, at(10))
    plan(world, at(10, 11))
    (line,) = deliveries("change").get().lines
    assert line.startswith("New: ")


def test_one_failing_tournament_does_not_stop_the_others(world, monkeypatch):
    from core.notifications import planner as planner_mod

    other = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=other, enabled=True)
    queue_due(at(8))  # baseline both before anything breaks
    assert queue_due(at(13, 40)) == 1, "queued in the window"
    real = planner_mod.plan_tournament
    seen = []

    def flaky(tournament, *a, **k):
        seen.append(tournament.pk)
        if len(seen) == 1:  # the first one tried breaks; the second must still be planned
            raise RuntimeError("boom")
        return real(tournament, *a, **k)

    monkeypatch.setattr(planner_mod, "plan_tournament", flaky)
    _, problem = plan_due(at(13, 41))
    broken = {world.tournament.pk: world.tournament, other.pk: other}[seen[0]]
    assert problem == f"planning failed for: {broken.slug}"
    assert set(seen) == {world.tournament.pk, other.pk}
    assert len(seen) == 2


@pytest.mark.sweep
def test_long_titles_and_addresses_fit_the_columns(world):
    world.home.name = "H" * 120
    world.home.save()
    world.away.name = "A" * 120
    world.away.save()
    long_email = "x" * 240 + "@e.test"
    world.home.contacts.create(email=long_email, kind="mentor")
    optins.record_optin(world.tournament, long_email, source="host")
    plan(world, at(8))
    plan(world, at(13, 40))
    assert all(len(s.title) <= 200 for s in NotifiedItemState.objects.all())
    keys = [d.dedupe_key for d in deliveries("reminder")]
    assert len(keys) == 2 and all(len(k) <= 255 for k in keys)
