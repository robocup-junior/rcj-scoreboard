"""Reminders and change notices (#184, PR 3). The planner takes ``now`` as an argument."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from core.models import (
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications.planner import plan_all
from core.notifications.wording import fmt_when
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
)
from core.tests.notification_planner_helpers import at, change_world, deliveries, move, plan, raw
from core.tests.notification_planner_helpers import world as world
from soccer.models import Match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


def test_mail_times_keys_and_a_login_only_referee():
    from django.utils import timezone

    from core.notifications.items import soccer_referee_items
    from core.notifications.planner import fit_key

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
    assert [i.scope for i in soccer_referee_items(referee.tournament)] == [("referee", referee.pk)]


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
    assert len(change.payload["lines"]) == 1
    assert "17:00" in change.payload["lines"][0] and "14:00" in change.payload["lines"][0]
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
    line = changes().order_by("id").last().payload["lines"][0]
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
    line = changes().order_by("id").last().payload["lines"][0]
    assert "→ Away FC" in line.split("Opponent: ")[1], "a placeholder filled in says so"

    kept = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(20), field=world.field
    )
    Match.objects.filter(pk=world.match.pk).delete()
    plan(world, at(14, 0))
    plan(world, at(14, 10))
    lines = changes().order_by("id").last().payload["lines"]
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
    assert changes().order_by("id").last().payload["lines"][0].startswith("Cancelled")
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


def test_one_failing_tournament_does_not_stop_the_others(world, monkeypatch):
    from core.notifications import planner as planner_mod

    other = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=other, enabled=True)
    plan_all(at(8))  # baseline both before anything breaks
    assert plan_all(at(13, 40)) == 1, "plan_all queues in the window"
    real = planner_mod.plan_tournament
    seen = []

    def flaky(tournament, *a, **k):
        seen.append(tournament.pk)
        if len(seen) == 1:  # the first one tried breaks; the second must still be planned
            raise RuntimeError("boom")
        return real(tournament, *a, **k)

    monkeypatch.setattr(planner_mod, "plan_tournament", flaky)
    with pytest.raises(planner_mod.PlanningFailed):
        plan_all(at(13, 41))
    assert set(seen) == {world.tournament.pk, other.pk}
    assert len(seen) == 2
